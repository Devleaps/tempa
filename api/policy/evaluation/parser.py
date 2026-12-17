"""Bash command parser using tree-sitter-bash for AST-based parsing.

This module provides accurate command parsing without relying on regex patterns.
It uses tree-sitter-bash to generate an AST and extract command components.

tempa: upstream parses with bashlex (GPLv3+). Tempa parses with tree-sitter-bash
(py-tree-sitter, MIT), the grammar the CLI uses (client/src/policy/parser.ts), and
gives the same ParsedCommand tree; the parity corpora in api/tests/policy_parity/
hold the two to each other (TEMPA-312). Three tree-sitter-bash bugs are worked
around here: here-documents (cut out before parsing), redirect binding
(`a && b > f` redirects b) and `$'...'` (an unknown value).
"""

import dataclasses
import re
import threading
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Set, Tuple, Union

import tree_sitter_bash
from tree_sitter import Language, Node, Parser


class ParseError(Exception):
    """Raised when command parsing fails."""

    pass


# More statements than this (loops unrolled per item) is not worth evaluating
MAX_STATEMENTS = 200
# A for loop over more literal items is evaluated once, with its variable unknown
MAX_FOR_ITEMS = 20

# $( or a backtick not escaped by an odd number of backslashes
_UNESCAPED_SUBSTITUTION = re.compile(r"(?<!\\)(?:\\\\)*(?:\$\(|`)")

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NAME_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*")
# A substituted value with these would be split or globbed by the shell
_UNSAFE_VALUE_CHARS = set(" \t\n*?[")

# Builtins that set the variables named in their arguments
_DECLARING = {"export", "declare", "typeset", "local", "readonly"}
_ASSIGNING = {"read", "mapfile", "readarray", "getopts", "let", "unset", "printf"}
# Builtins that can set any variable
_ENV_REPLACING = {"source", ".", "eval"}
# Variables that change how the shell expands words and resolves cd
_SHELL_BEHAVIOUR_VARS = ("IFS", "HOME", "CDPATH")
# Variables that change which program runs or what it loads (PATH=. git
# status runs ./git). Keep in step with export_sensitive in
# policies/universal/export.rego.
_SENSITIVE_VARS = {
    "BASH_ENV", "ENV", "IFS", "HOME", "SHELLOPTS", "BASHOPTS",
    "PROMPT_COMMAND", "NODE_OPTIONS", "PYTHONSTARTUP", "PYTHONHOME",
    "PERL5OPT", "RUBYOPT", "JAVA_TOOL_OPTIONS", "PAGER", "EDITOR", "VISUAL",
    "SSH_ASKPASS", "SUDO_ASKPASS", "MANPAGER", "LESSOPEN", "LESSCLOSE",
    "BROWSER", "PS1", "PS4", "ZDOTDIR", "PERL5LIB", "RUBYLIB",
}
_SENSITIVE_VAR_PREFIXES = ("LD_", "DYLD_", "GIT_")

# Commands known to use subcommands
_SUBCOMMAND_EXECUTABLES = {
    "git", "docker", "podman", "kubectl", "terraform", "terragrunt", "gh",
    "az", "gcloud", "aws", "npm", "pip", "uv", "cargo", "ruff", "mypy",
    "black", "pytest", "vale",
}

# Argument nodes: everything tree-sitter-bash puts where bashlex has a word
_WORD_TYPES = {
    "word", "string", "raw_string", "ansi_c_string", "translated_string",
    "concatenation", "simple_expansion", "expansion", "command_substitution",
    "process_substitution", "number", "brace_expression",
}
# Kept verbatim in a word's value: the shell expands them later
_VERBATIM = {
    "command_substitution", "process_substitution", "expansion", "simple_expansion",
}
_REDIRECT_TYPES = {"file_redirect", "heredoc_redirect", "herestring_redirect"}
_SEPARATORS = {";", "&", "\n", "&&", "||", ";;"}
_COMMAND_TYPES = {"command", "declaration_command", "unset_command", "test_command"}
_COMPOUND_TYPES = {
    "subshell", "compound_statement", "for_statement", "while_statement", "if_statement",
}
_LIST_LIKE = ("list", "pipeline", "negated_command")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(\\?[A-Za-z0-9_.-]+)")
_HEREDOC_PLACEHOLDER = re.compile(r"^__HEREDOC_(\d+)__$")

_LANGUAGE = Language(tree_sitter_bash.language())
# A tree-sitter Parser is not thread-safe; FastAPI runs handlers in a thread pool
_parsers = threading.local()


def _parser() -> Parser:
    parser = getattr(_parsers, "parser", None)
    if parser is None:
        parser = Parser(_LANGUAGE)
        _parsers.parser = parser
    return parser


def is_sensitive_variable(name: str) -> bool:
    return (
        "PATH" in name
        or name.startswith(_SENSITIVE_VAR_PREFIXES)
        or name in _SENSITIVE_VARS
    )


# File tests of test / [: the operand(s) name a path
TEST_UNARY_FILE_OPS = {
    "-a", "-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-p", "-S",
    "-b", "-c", "-g", "-u", "-k", "-O", "-G", "-N",
}
TEST_BINARY_FILE_OPS = {"-nt", "-ot", "-ef"}
# After these, a test expression starts again (so -a there is "file exists")
TEST_EXPRESSION_STARTS = {"!", "(", "-a", "-o"}


def file_test_operands(words: List[str]) -> List[str]:
    """Return the operands of file tests in a test / [ expression, in order.

    -a is "file exists" where an expression starts and "and" between two
    expressions: [ -a x ] tests x, [ -f a -a -f b ] tests a and b.
    """
    if words and words[-1] == "]":
        words = words[:-1]
    paths = []
    for i, word in enumerate(words):
        has_next = i + 1 < len(words)
        starts_expression = i == 0 or words[i - 1] in TEST_EXPRESSION_STARTS
        if word in TEST_UNARY_FILE_OPS and has_next:
            if word != "-a" or starts_expression:
                paths.append(words[i + 1])
        elif word in TEST_BINARY_FILE_OPS and has_next and i > 0:
            paths.extend([words[i - 1], words[i + 1]])
    return paths


@dataclass
class ParsedCommand:
    """Represents a parsed bash command with all its components.

    Attributes:
        executable: The command name (e.g., "git", "docker", "pytest"); empty
            for a group or an assignment-only statement
        subcommand: Optional subcommand (e.g., "add" for "git add")
        arguments: Positional arguments (excludes flags and options)
        flags: Boolean flags (e.g., ["--force", "-v"])
        options: Options with values (e.g., {"-m": "message", "--tag": "v1.0"})
        repeated_options: Earlier values of an option given more than once
        redirects: List of redirect operations (e.g., [(">>", "output.log")])
        pipes: List of piped commands
        chained: List of chained commands (&&, ||, ;), and every statement of
            loops, conditionals and brace groups, flattened in order
        process_substitutions: Commands from <(...), >(...), $(...) and `...`
        expanded_words: Words whose value is not known before running
        test_paths: For test and [, the operands of file tests, in order
        group: Statements of a subshell, when this is one
        operator: The list operator after this statement (&&, ||, ;, &)
        location_unknown_before: The working directory is unknown here
        location_unknown_after: The working directory is unknown after this
        sensitive_assignment: Sets a variable such as PATH that changes what
            runs, for the shell (PATH=.) or for this command (PATH=. git)
        original: Original command string
        pos: Position tuple (start, end) in original string for text extraction
    """

    executable: str
    subcommand: Optional[str] = None
    arguments: List[str] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)
    options: Dict[str, str] = field(default_factory=dict)
    repeated_options: Dict[str, List[str]] = field(default_factory=dict)
    redirects: List[Tuple[str, str]] = field(default_factory=list)
    pipes: List["ParsedCommand"] = field(default_factory=list)
    chained: List["ParsedCommand"] = field(default_factory=list)
    process_substitutions: List["ParsedCommand"] = field(default_factory=list)
    expanded_words: List[str] = field(default_factory=list)
    test_paths: List[str] = field(default_factory=list)
    group: Optional[List["ParsedCommand"]] = None
    operator: Optional[str] = None
    location_unknown_before: bool = False
    location_unknown_after: bool = False
    sensitive_assignment: bool = False
    original: str = ""
    pos: Optional[Tuple[int, int]] = None

    def get_command_text(self) -> str:
        """Extract this command's text from the original string using position info."""
        if self.pos and self.original:
            return self.original[self.pos[0] : self.pos[1]].strip()
        return self.original


@dataclass
class _Heredoc:
    op: str
    delimiter: str
    dash: bool


class _Source:
    """The text tree-sitter parsed (here-document bodies cut out) and how its
    positions map to the command as given.

    tree-sitter gives byte offsets into the UTF-8 text; the parser works in
    character offsets.
    """

    def __init__(self, original: str, text: str, origin: List[int]):
        self.original = original
        self.text = text
        self.origin = origin
        data = text.encode("utf-8")
        self._chars: Optional[List[int]] = None
        if len(data) != len(text):
            chars = []
            for index, char in enumerate(text):
                chars.extend([index] * len(char.encode("utf-8")))
            chars.append(len(text))
            self._chars = chars

    def start(self, node: Node) -> int:
        return self._char(node.start_byte)

    def end(self, node: Node) -> int:
        return self._char(node.end_byte)

    def _char(self, offset: int) -> int:
        return offset if self._chars is None else self._chars[offset]

    def slice(self, node: Node) -> str:
        return self.text[self.start(node) : self.end(node)]

    def pos(self, node: object) -> Optional[Tuple[int, int]]:
        """Where the node is in the command as given."""
        if not isinstance(node, Node):
            return None
        return self.origin[self.start(node)], self.origin[self.end(node)]


def _cut_heredocs(command: str, heredocs: List[_Heredoc]) -> Tuple[str, List[int]]:
    """Cut the here-document bodies out of the command, as the shell reads them.

    tree-sitter-bash mis-parses here-documents followed by more redirects, a
    pipe or && on the same line (the rest of the line, or the body, ends up
    inside the heredoc_redirect). Each is replaced by a placeholder redirect:
    `cat << EOF > x` becomes `cat < __HEREDOC_0__ > x`.

    Returns the text and, per character of it (and its end), the position in
    the command it comes from.
    """
    lines = command.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    out: List[str] = []
    origin: List[int] = []
    # Where the line before ends: a statement ending there ends before the
    # here-document bodies that follow it
    line_end = 0
    i = 0
    while i < len(lines):
        line, line_start = lines[i], starts[i]
        if out:
            out.append("\n")
            origin.append(line_end)
        line_end = line_start + len(line)
        pending: List[_Heredoc] = []
        cursor = 0
        for match in _HEREDOC.finditer(line):
            before = line[: match.start()]
            if before.count("'") % 2 or before.count('"') % 2:
                continue  # quoted
            dash = match.group(1)
            doc = _Heredoc(
                op=f"<<{dash}", delimiter=match.group(2).removeprefix("\\"), dash=bool(dash)
            )
            pending.append(doc)
            heredocs.append(doc)
            out.append(line[cursor : match.start()])
            origin.extend(range(line_start + cursor, line_start + match.start()))
            placeholder = f"< __HEREDOC_{len(heredocs) - 1}__"
            out.append(placeholder)
            origin.extend([line_start + match.start()] * len(placeholder))
            cursor = match.end()
        out.append(line[cursor:])
        origin.extend(range(line_start + cursor, line_start + len(line)))
        for doc in pending:
            body = []
            i += 1
            while i < len(lines):
                raw = lines[i]
                candidate = raw.lstrip("\t") if doc.dash else raw
                if candidate == doc.delimiter:
                    break
                body.append(raw)
                i += 1
            if i >= len(lines):
                raise ParseError(
                    "Command too complex for policy validation: here-document "
                    "delimited by end-of-file"
                )
            if _UNESCAPED_SUBSTITUTION.search("\n".join(body)):
                raise ParseError("Command substitution in here-document not supported")
        i += 1
    origin.append(line_end)
    return "".join(out), origin


@dataclass
class _Context:
    """Parser state while walking one shell.

    env holds the variables assigned earlier in the command: a value when it
    is known, None when it is not. Variables that are not in env come from
    the caller's environment and are unknown too.
    """

    source: _Source
    env: Dict[str, Optional[str]]
    budget: List[int]
    # An assignment here may not run: after && or ||, or inside a loop or if
    conditional: bool = False
    # Inside a loop or if: a cd here leaves the directory unknown
    in_compound: bool = False

    @property
    def original(self) -> str:
        return self.source.original

    def subshell(self) -> "_Context":
        return dataclasses.replace(
            self, env=dict(self.env), conditional=False, in_compound=False
        )

    def with_conditional(
        self, conditional: bool, in_compound: Optional[bool] = None
    ) -> "_Context":
        return dataclasses.replace(
            self,
            conditional=conditional,
            in_compound=self.in_compound if in_compound is None else in_compound,
        )

    def assign(self, word: str, value: Optional[str]) -> None:
        name = word.split("=", 1)[0]
        match = _NAME_PREFIX.match(name)
        if not match:
            return
        if match.group(0) != name or self.conditional:
            # X+=y, X[0]=y, or an assignment that may not run
            value = None
        self.env[match.group(0)] = value

    def forget_all(self) -> None:
        """After source or eval, any variable may have been set."""
        self.env.clear()
        self.env.update({name: None for name in _SHELL_BEHAVIOUR_VARS})

    def spend(self) -> None:
        self.budget[0] -= 1
        if self.budget[0] < 0:
            raise ParseError("Command too large for policy validation")


def _walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _word_value(node: Node, source: _Source) -> str:
    """The value of a word: quotes and backslashes removed, expansions kept
    as written (the shell expands them later)."""
    if node.type in _VERBATIM:
        return source.slice(node)
    text = source.text
    verbatim: List[Tuple[int, int]] = []
    walk = _walk(node)
    next(walk)
    for n in walk:
        start, end = source.start(n), source.end(n)
        inside = any(start >= s and end <= e for s, e in verbatim)
        if n.type in _VERBATIM and not inside:
            verbatim.append((start, end))
    ranges = {start: end for start, end in verbatim}
    out = []
    i = source.start(node)
    end = source.end(node)
    in_double = False
    while i < end:
        if i in ranges:
            out.append(text[i : ranges[i]])
            i = ranges[i]
            continue
        c = text[i]
        following = text[i + 1] if i + 1 < len(text) else ""
        if in_double:
            if c == '"':
                in_double = False
            elif c == "\\" and i + 1 < end and following and following in '"\\$`\n':
                if following != "\n":
                    out.append(following)
                i += 1
            else:
                out.append(c)
        elif c == "'":
            close = text.find("'", i + 1)
            close = end if close < 0 else close
            out.append(text[i + 1 : close])
            i = close
        elif c == "$" and following == "'":
            # $'...' is never decoded: $ plus the text without backslashes,
            # as bashlex read it
            close = text.find("'", i + 2)
            close = end if close < 0 else close
            out.append("$" + re.sub(r"\\(.)", r"\1", text[i + 2 : close], flags=re.S))
            i = close
        elif c == '"':
            in_double = True
        elif c == "\\" and i + 1 < end:
            if following != "\n":
                out.append(following)
            i += 1
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _command_words(node: Node, source: _Source) -> List[str]:
    """The first word and the plain words of a command-like node."""
    if node.type == "command":
        words = []
        for i, child in enumerate(node.children):
            if child.type == "command_name":
                words.append(_word_value(child.children[0], source))
            elif child.type in _WORD_TYPES and node.field_name_for_child(i) == "argument":
                words.append(_word_value(child, source))
        return words
    if node.type in ("declaration_command", "unset_command"):
        return [
            _word_value(child, source) if child.is_named else child.type
            for child in node.children
        ]
    return []


def _assigned_names(nodes: List[Node], source: _Source) -> Optional[Set[str]]:
    """Names of the variables the nodes may assign; None if it may be any."""
    names = set()
    for root in nodes:
        for n in _walk(root):
            if n.type == "variable_assignment":
                names.add(source.slice(n).split("=", 1)[0])
            elif n.type == "for_statement":
                variable = n.child_by_field_name("variable")
                names.add(source.slice(variable) if variable is not None else "")
            elif n.type in ("command", "declaration_command", "unset_command"):
                words = _command_words(n, source)
                if not words:
                    continue
                if words[0] in _ENV_REPLACING:
                    return None
                if words[0] in _DECLARING | _ASSIGNING:
                    names.update(w.split("=", 1)[0] for w in words[1:])
    return {m.group(0) for m in map(_NAME_PREFIX.match, names) if m}


def _known_output(command: ParsedCommand) -> Optional[str]:
    """What a command substitution prints, when that is known: a plain echo
    of literal words."""
    if (
        command.executable == "echo"
        and not command.flags
        and not command.options
        and not command.redirects
        and not command.expanded_words
        and not command.chained
        and not command.pipes
        and not command.process_substitutions
    ):
        return " ".join(command.arguments)
    return None


def _contains_cd(node: Node, source: _Source) -> bool:
    return any(
        n.type == "command" and (_command_words(n, source) or [None])[0] == "cd"
        for n in _walk(node)
    )


def _moves_cwd(node: Node, statements: List[ParsedCommand], source: _Source) -> bool:
    """Whether a loop body can cd: a literal cd, or one whose name comes from
    a variable (C=cd; while ...; do $C ..; done). A cd in a pipeline runs in a
    subshell and moves nothing."""
    return _contains_cd(node, source) or any(
        statement.executable == "cd" and not statement.pipes
        for statement in statements
    )


def _is_likely_subcommand(executable: str, word: str) -> bool:
    """Heuristic to determine if word is a subcommand.

    Commands like git, docker, kubectl, terraform commonly have subcommands;
    subcommands typically don't have path separators or extensions.
    """
    return executable in _SUBCOMMAND_EXECUTABLES and "/" not in word and "." not in word


def _list_operators(nodes: List[Node]) -> Set[str]:
    """The operators that join the statements of a body (lists flattened)."""
    operators = set()
    for n in nodes:
        split = _split_pipeline(n)
        body = n.child_by_field_name("body") if n.type == "redirected_statement" else None
        if n.type == "list":
            operators |= _list_operators(n.children)
        elif split is not None:
            operators |= _list_operators(split.before)
        elif body is not None and body.type == "list":
            # a && b > f, read by tree-sitter-bash as (a && b) > f
            operators |= _list_operators([body])
        elif not n.is_named:
            operators.add(n.type)
    return operators


def _rightmost(node: Node) -> Node:
    """The command a redirect after a list or pipeline belongs to."""
    if node.type in _LIST_LIKE:
        named = [c for c in node.children if c.is_named and c.type != "comment"]
        if not named:
            raise ParseError("Empty statement")
        return _rightmost(named[-1])
    if node.type in _COMPOUND_TYPES:
        raise ParseError("Redirects on compound commands not supported")
    return node


@dataclass
class _SplitPipeline:
    """The pipeline part of `a && b 2>/dev/null | c`.

    tree-sitter-bash reads it as `(a && b 2>/dev/null) | c`; the shell runs
    `a && (b 2>/dev/null | c)`. The list before b stays in the enclosing
    sequence (`before`), and b with its redirects starts the pipeline.
    """

    before: List[Node]
    elements: List[Node]
    target: Node
    redirects: List[Node]
    is_named: bool = True
    type: str = "split_pipeline"


def _split_pipeline(node: Node) -> Optional[_SplitPipeline]:
    """The pipeline split where tree-sitter-bash pipes a whole list; None
    when the pipeline is read as the shell reads it."""
    if node.type != "pipeline":
        return None
    elements = [c for c in node.children if c.is_named and c.type != "comment"]
    first = elements[0] if elements else None
    if first is None or first.type != "redirected_statement":
        return None
    body = first.child_by_field_name("body")
    if body is None or body.type != "list":
        return None
    # A list is (left, operator, right), nested to the left
    right = body.children[-1]
    piped = (
        [c for c in right.children if c.is_named and c.type != "comment"]
        if right.type == "pipeline"
        else [right]
    )
    return _SplitPipeline(
        before=body.children[:-1],
        elements=piped + elements[1:],
        target=_rightmost(right),
        redirects=[c for c in first.children if c.type in _REDIRECT_TYPES],
    )


# A part of a command, in order: ("literal", str) or ("word" | "assignment" |
# "redirect", Node)
_Part = Tuple[str, Union[str, Node]]


def _is_tilde_word(node: Node) -> bool:
    """In [ -f ~/x ], tree-sitter-bash reads ~ as a unary operator on /x; the
    shell sees one word, ~/x."""
    return (
        node.type == "unary_expression"
        and node.child_count > 0
        and node.children[0].type == "~"
    )


def _command_parts(node: Node) -> List[_Part]:
    """The parts of a command-like node in order: words, prefix assignments
    and redirects."""
    if node.type == "variable_assignment":
        return [("assignment", node)]
    children = node.children
    if node.type == "variable_assignments":
        return [("assignment", c) for c in children if c.is_named]
    if node.type == "test_command":
        leaves: List[_Part] = []

        def collect(n: Node) -> None:
            if n.type in _WORD_TYPES or _is_tilde_word(n):
                leaves.append(("word", n))
            elif n.child_count == 0 or n.type == "test_operator":
                leaves.append(("literal", n.text.decode("utf-8") if n.text else ""))
            else:
                for c in n.children:
                    collect(c)

        collect(node)
        return leaves
    declaring = node.type in ("declaration_command", "unset_command")
    parts: List[_Part] = []
    for i, c in enumerate(children):
        field_name = node.field_name_for_child(i)
        if c.type == "variable_assignment" and node.type == "command":
            parts.append(("assignment", c))
        elif c.type == "command_name":
            parts.append(("word", c.children[0]))
        elif c.type in _REDIRECT_TYPES:
            parts.append(("redirect", c))
        elif not c.is_named and declaring:
            parts.append(("literal", c.type))
        elif c.type in ("variable_assignment", "variable_name"):
            parts.append(("word", c))
        elif c.type in _WORD_TYPES and (field_name == "argument" or node.type != "command"):
            parts.append(("word", c))
        elif c.type != "comment" and c.is_named:
            raise ParseError(f"Unsupported part: {c.type}")
    return parts


def _test_paths(executable: str, words: List[str]) -> List[str]:
    """The paths a test, [ or [[ checks."""
    if executable == "[[":
        # tempa: bashlex could not parse [[ ]]; tree-sitter-bash can, so its
        # file tests are checked like those of [ ]
        return file_test_operands(words[:-1] if words[-1:] == ["]]"] else words)
    if executable in ("test", "["):
        return file_test_operands(words)
    return []


def _track_assignments(
    executable: str, words: List[str], expanded: List[str], ctx: _Context
) -> None:
    """Keep the known variables in step with builtins that set them."""
    if executable in _ENV_REPLACING:
        ctx.forget_all()
    elif executable in _DECLARING:
        # declare -n X=Y makes $X read Y: with any flag, values are unknown
        with_flags = any(word.startswith("-") for word in words)
        for word in words:
            if "=" in word:
                known = not with_flags and word not in expanded
                ctx.assign(word, word.split("=", 1)[1] if known else None)
    elif executable in _ASSIGNING:
        for word in words:
            ctx.assign(word, None)


def _substitute(
    node: Node, spans: List[Tuple[int, int, Optional[str]]], ctx: _Context
) -> Optional[str]:
    """Replace $X, ${X} and $(echo ...) with their known values.

    Returns None when a value is unknown or the quoting is anything but
    plain double quotes; the word is then treated as expanded.
    """
    source = ctx.source
    raw = source.slice(node)
    if "'" in raw or "\\" in raw or "IFS" in ctx.env:
        # A changed IFS splits values on other characters
        return None
    result = ""
    cursor = source.start(node)
    for start, end, value in spans:
        if value is None or any(c in _UNSAFE_VALUE_CHARS for c in value):
            return None
        result += source.text[cursor:start] + value
        cursor = end
    result += source.text[cursor : source.end(node)]
    return result.replace('"', "")


class _Parse:
    """One parse: the here-documents cut out of the command and the
    redirects moved to the command they belong to."""

    def __init__(self) -> None:
        self.heredocs: List[_Heredoc] = []
        self.extra_redirects: Dict[int, List[Node]] = {}

    @staticmethod
    def sequence_node(statements: List[ParsedCommand], original: str) -> ParsedCommand:
        """The first statement, carrying the rest in .chained."""
        if not statements:
            return ParsedCommand(executable="", group=[], original=original)
        first = statements[0]
        first.chained = statements[1:]
        return first

    @staticmethod
    def group(
        statements: List[ParsedCommand], node: Optional[Node], ctx: _Context
    ) -> ParsedCommand:
        """A subshell: its statements run in order, but a cd inside it does
        not move the statements after it."""
        return ParsedCommand(
            executable="",
            group=statements,
            original=ctx.original,
            pos=ctx.source.pos(node),
        )

    def sequence(
        self, nodes: List[Node], ctx: _Context, top_level: bool = False
    ) -> List[ParsedCommand]:
        """Statements and separators in order (a program, a body, a list).

        At the top level a newline only separates two statements: it sets no
        operator.
        """
        flat: List[Union[Node, _SplitPipeline]] = []

        def flatten(n: Node) -> None:
            split = _split_pipeline(n)
            if n.type == "list":
                for c in n.children:
                    flatten(c)
            elif split is not None:
                for c in split.before:
                    flatten(c)
                flat.append(split)
            else:
                flat.append(n)

        for n in nodes:
            flatten(n)

        statements: List[ParsedCommand] = []
        conditional = False
        for i, part in enumerate(flat):
            if part.type == ";;":
                # Only case uses ;; (and case is not supported): bash refuses it
                raise ParseError("Command too complex for policy validation: ;;")
            if not part.is_named:
                if part.type in _SEPARATORS:
                    # After && or ||, the next part may or may not run
                    conditional = part.type in ("&&", "||")
                continue
            if part.type == "comment":
                continue
            following = flat[i + 1] if i + 1 < len(flat) else None
            op = None
            if following is not None and not following.is_named and following.type in _SEPARATORS:
                op = following.type
            if op == "\n" and top_level:
                op = None
            if op == "&":
                # Backgrounded: runs in a subshell, so its cd and assignments
                # do not reach the next statement
                part_statements = [
                    self.group(self.statements(part, ctx.subshell()), part, ctx)
                ]
            else:
                part_ctx = ctx.with_conditional(ctx.conditional or conditional)
                part_statements = self.statements(part, part_ctx)
            if part_statements and part_statements[-1].operator is None:
                part_statements[-1].operator = op
            statements.extend(part_statements)
        return statements

    def statements(
        self, node: Union[Node, "_SplitPipeline"], ctx: _Context
    ) -> List[ParsedCommand]:
        """Flatten a node into the statements the shell runs."""
        if isinstance(node, _SplitPipeline):
            return [self.split_pipeline(node, ctx)]
        kind = node.type
        if kind == "list" or _split_pipeline(node) is not None:
            return self.sequence([node], ctx)
        if kind == "pipeline":
            return [self.pipeline(node, ctx)]
        if kind == "negated_command":
            # "! cmd": a single command, run in this shell
            statements = [
                s
                for c in node.children
                if c.is_named
                for s in self.statements(c, ctx)
            ]
            if len(statements) == 1:
                return statements
            return [self.group(statements, node, ctx)]
        if kind == "redirected_statement":
            return self.redirected(node, ctx)
        if kind in ("variable_assignment", "variable_assignments"):
            return [self.command(node, ctx, [], node)]
        if kind == "subshell":
            inner = self.sequence(node.children[1:-1], ctx.subshell())
            return [self.group(inner, node, ctx)]
        if kind == "compound_statement":
            return self.sequence(node.children[1:-1], ctx)
        if kind == "for_statement":
            if node.children[0].type == "select":
                # tree-sitter-bash reads select as a for loop; it runs its
                # body with whatever the user picks, any number of times
                raise ParseError("Compound command not supported: select")
            return self.for_statements(node, ctx)
        if kind in ("while_statement", "if_statement"):
            return self.conditional_statements(node, ctx)
        if kind == "function_definition":
            raise ParseError("Unsupported node in list: function")
        if kind in ("case_statement", "c_style_for_statement"):
            raise ParseError(f"Compound command not supported: {kind}")
        if kind in _COMMAND_TYPES:
            return [self.command(node, ctx, [], node)]
        raise ParseError(f"Unsupported node kind: {kind}")

    def redirected(self, node: Node, ctx: _Context) -> List[ParsedCommand]:
        body = node.child_by_field_name("body")
        redirects = [c for c in node.children if c.type in _REDIRECT_TYPES]
        if body is not None and body.type in _COMPOUND_TYPES:
            raise ParseError("Redirects on compound commands not supported")
        if body is not None and body.type in _LIST_LIKE:
            # tree-sitter-bash reads `a && b > f` as `(a && b) > f`; the shell
            # gives the redirect to b
            last = _rightmost(body)
            self.extra_redirects[last.id] = redirects + self.extra_redirects.get(last.id, [])
            return self.statements(body, ctx)
        given = redirects + self.extra_redirects.get(node.id, [])
        return [self.command(body, ctx, given, node)]

    def pipeline(self, node: Node, ctx: _Context) -> ParsedCommand:
        elements = [c for c in node.children if c.is_named and c.type != "comment"]
        return self.pipe(elements, ctx)

    def split_pipeline(self, split: "_SplitPipeline", ctx: _Context) -> ParsedCommand:
        # The redirects belong to the last command before the first pipe
        target = split.target
        self.extra_redirects[target.id] = split.redirects + self.extra_redirects.get(
            target.id, []
        )
        return self.pipe(split.elements, ctx)

    def pipe(self, elements: List[Node], ctx: _Context) -> ParsedCommand:
        if not elements:
            raise ParseError("Empty pipeline")
        # Every element of a pipeline runs in its own subshell
        commands = []
        for element in elements:
            statements = self.statements(element, ctx.subshell())
            if len(statements) == 1:
                commands.append(statements[0])
            else:
                # As a group, so a later .chained cannot overwrite the rest
                # of { a; b; } | c
                commands.append(self.group(statements, element, ctx))
        result = commands[0]
        result.pipes = commands[1:]
        return result

    @staticmethod
    def enter_conditional(node: Node, ctx: _Context) -> _Context:
        """Context for the inside of a loop or if.

        Variables it assigns are unknown from its start: a loop can reach any
        statement after any number of iterations, and after an if there is no
        telling which branch ran.
        """
        names = _assigned_names([node], ctx.source)
        if names is None:
            ctx.forget_all()
        else:
            for name in names:
                ctx.env[name] = None
        return ctx.with_conditional(True, in_compound=True)

    def conditional_statements(self, node: Node, ctx: _Context) -> List[ParsedCommand]:
        """while/until/if: every condition and branch, flattened in order."""
        inner = self.enter_conditional(node, ctx)
        parts: List[Node] = []

        def collect(n: Node) -> None:
            for c in n.children:
                if c.type in ("do_group", "elif_clause", "else_clause"):
                    collect(c)
                elif c.is_named or c.type in _SEPARATORS:
                    parts.append(c)

        collect(node)
        statements = self.sequence(parts, inner)
        if (
            node.type != "if_statement"
            and statements
            and _moves_cwd(node, statements, ctx.source)
        ):
            # A cd in an earlier iteration moves every later statement
            statements[0].location_unknown_before = True
        return statements

    def for_statements(self, node: Node, ctx: _Context) -> List[ParsedCommand]:
        """for VAR in ITEMS: the body once per literal item, else once with
        VAR unknown."""
        source = ctx.source
        variable_node = node.child_by_field_name("variable")
        var = source.slice(variable_node) if variable_node is not None else ""
        children = node.children
        has_in = any(c.type == "in" for c in children)
        words = (
            [c for i, c in enumerate(children) if node.field_name_for_child(i) == "value"]
            if has_in
            else []
        )
        body_node = node.child_by_field_name("body")
        body = (
            [c for c in body_node.children if c.type not in ("do", "done")]
            if body_node is not None
            else []
        )

        statements: List[ParsedCommand] = []
        items: List[str] = []
        literal = has_in
        substitutions: List[ParsedCommand] = []
        for w in words:
            value, expanded, subs = self.word(w, ctx)
            substitutions.extend(subs)
            raw = source.slice(w)
            if expanded or any(c in raw for c in "*?[{~"):
                # Globs and brace expansion become other items at run time
                literal = False
            if value is not None:
                items.append(value)
        if substitutions:
            # for f in $(cmd): cmd runs once, before the loop
            ctx.spend()
            statements.append(
                ParsedCommand(
                    executable="",
                    group=[],
                    process_substitutions=substitutions,
                    original=ctx.original,
                    pos=source.pos(node),
                )
            )

        body_names = _assigned_names(body, source)
        reassigned = body_names is None or var in body_names
        inner = self.enter_conditional(node, ctx)
        if literal and not reassigned and 0 < len(items) <= MAX_FOR_ITEMS:
            for item in items:
                inner.env[var] = item
                statements.extend(self.sequence(body, inner))
        else:
            inner.env[var] = None
            body_statements = self.sequence(body, inner)
            if body_statements and _moves_cwd(node, body_statements, source):
                # A cd in an earlier iteration moves every later statement
                body_statements[0].location_unknown_before = True
            statements.extend(body_statements)
        inner.env[var] = None
        return statements

    def word(
        self, node: Node, ctx: _Context
    ) -> Tuple[Optional[str], bool, List[ParsedCommand]]:
        """The value of a word node after the shell expands it.

        Returns (value, expanded, substitutions). value is None when the word
        expands to nothing, as an unquoted $(echo) does. expanded means the
        value is not known before running; substitutions are the $(...) and
        <(...) commands the word runs, each as a sequence of statements.
        """
        source = ctx.source
        text = source.text
        # Shell quoting removed, so policies see the path the shell will use:
        # '/etc/passwd' -> /etc/passwd
        value = _word_value(node, source)
        substitutions: List[ParsedCommand] = []
        # (start, end, value) of each part the shell replaces; None if unknown
        spans: List[Tuple[int, int, Optional[str]]] = []

        def visit(n: Node) -> None:
            start, end = source.start(n), source.end(n)
            if n.type == "command_substitution":
                substitution = self.substitution(n, ctx)
                substitutions.append(substitution)
                spans.append((start, end, _known_output(substitution)))
            elif n.type == "process_substitution":
                substitutions.append(self.substitution(n, ctx))
            elif n.type == "arithmetic_expansion":
                raise ParseError(
                    "Command too complex for policy validation: arithmetic expansion"
                )
            elif n.type in ("simple_expansion", "expansion"):
                if n.type == "simple_expansion":
                    name = text[start + 1 : end]
                else:
                    name = text[start + 2 : end - 1]
                known = ctx.env.get(name) if _NAME.match(name) else None
                spans.append((start, end, known))
            elif n.type == "ansi_c_string":
                # Never decoded (cat $'\x2fetc/passwd'): an unknown value
                spans.append((start, end, None))
            elif n.type == "raw_string":
                # Copied from bashlex: '$R'/x still counts as an expansion of
                # $R ('$R' on its own does not)
                whole = (start, end) == (source.start(node), source.end(node))
                if not whole and re.search(r"\$[A-Za-z_{]", text[start:end]):
                    spans.append((start, end, None))
            else:
                for c in n.children:
                    visit(c)

        visit(node)
        start = source.start(node)
        if "HOME" in ctx.env and text[start : start + 1] == "~":
            # ~ at the start of an unquoted word is $HOME, which the command
            # itself changed
            spans.insert(0, (start, start + 1, None))

        if not spans:
            return value, False, substitutions
        spans.sort(key=lambda span: span[0])
        substituted = _substitute(node, spans, ctx)
        if substituted is None:
            return value, True, substitutions
        if substituted == "" and '"' not in source.slice(node):
            return None, False, substitutions
        return substituted, False, substitutions

    def substitution(self, node: Node, ctx: _Context) -> ParsedCommand:
        """A $(...) or <(...) body: runs in a subshell."""
        body = node.children[1:-1]
        if node.children[0].type != "`" and _list_operators(body) & {"&&", "||", "&"}:
            # tempa: bashlex refused &&, || and & in $(...) and <(...) (not in
            # backticks), so the command got no decision; kept, so that no
            # decision becomes more permissive
            raise ParseError(
                "Command too complex for policy validation: &&, || or & in $(...) or <(...)"
            )
        return self.sequence_node(self.sequence(body, ctx.subshell()), ctx.original)

    def command(
        self, node: Optional[Node], ctx: _Context, given: List[Node], span: Node
    ) -> ParsedCommand:
        """Parse a command-like node (with the redirects given for it) into a
        ParsedCommand."""
        ctx.spend()
        if node is not None and not given:
            redirect_nodes = self.extra_redirects.get(node.id, [])
        else:
            redirect_nodes = given
        items = _command_parts(node) if node is not None else []
        items += [("redirect", r) for r in redirect_nodes]

        words: List[str] = []
        redirects: List[Tuple[str, str]] = []
        process_substitutions: List[ParsedCommand] = []
        expanded_words: List[str] = []
        assignments: List[Tuple[Optional[str], bool]] = []
        for kind, item in items:
            if isinstance(item, str):
                words.append(item)
            elif kind == "word":
                value, expanded, subs = self.word(item, ctx)
                process_substitutions.extend(subs)
                if value is None:
                    continue
                if expanded:
                    expanded_words.append(value)
                words.append(value)
            elif kind == "assignment":
                # Prefix assignments (X=1 cmd) run their substitutions too
                value, expanded, subs = self.word(item, ctx)
                process_substitutions.extend(subs)
                # tempa: bashlex could not parse arrays (X=(a b)); their
                # values are unknown
                array = any(c.type == "array" for c in item.children)
                assignments.append((value, expanded or array))
            else:
                redirect = self.redirect(item, ctx, process_substitutions, expanded_words)
                if redirect is not None:
                    redirects.append(redirect)

        # Including the redirects moved here from after a list (a && b > f)
        pos = ctx.source.pos(span)
        for r in redirect_nodes:
            start, end = ctx.source.pos(r) or (0, 0)
            pos = (min(pos[0], start), max(pos[1], end)) if pos else (start, end)
        if not words:
            return self.assignment_only(
                assignments, redirects, process_substitutions, ctx, pos
            )
        return self.simple_command(
            words, assignments, redirects, process_substitutions, expanded_words, ctx, pos
        )

    def redirect(
        self,
        node: Node,
        ctx: _Context,
        substitutions: List[ParsedCommand],
        expanded_words: List[str],
    ) -> Optional[Tuple[str, str]]:
        source = ctx.source
        children = node.children
        op = next((c.type for c in children if not c.is_named), ">")
        if node.type == "heredoc_redirect":
            body = next((c for c in children if c.type == "heredoc_body"), None)
            if body is not None and _UNESCAPED_SUBSTITUTION.search(source.slice(body)):
                raise ParseError("Command substitution in here-document not supported")
            start = next((c for c in children if c.type == "heredoc_start"), None)
            return op, source.slice(start) if start is not None else ""
        destination = node.child_by_field_name("destination")
        if destination is None:
            destination = next((c for c in children if c.type in _WORD_TYPES), None)
        if destination is None:
            return None
        raw = source.slice(destination)
        if op in (">&", "<&") and re.fullmatch(r"\d+|-", raw):
            return None  # a file descriptor
        heredoc = _HEREDOC_PLACEHOLDER.match(raw) if op == "<" else None
        if heredoc:
            doc = self.heredocs[int(heredoc.group(1))]
            return doc.op, doc.delimiter
        value, expanded, subs = self.word(destination, ctx)
        substitutions.extend(subs)
        # Bash refuses an empty redirect target
        target = raw if value is None else value
        if value is None or expanded:
            expanded_words.append(target)
        return op, target

    @staticmethod
    def assignment_only(
        assignments: List[Tuple[Optional[str], bool]],
        redirects: List[Tuple[str, str]],
        substitutions: List[ParsedCommand],
        ctx: _Context,
        pos: Optional[Tuple[int, int]],
    ) -> ParsedCommand:
        """An assignment-only statement: sets shell variables and runs only
        its substitutions."""
        for value, expanded in assignments:
            if value is None:
                continue
            ctx.assign(value, None if expanded else value.split("=", 1)[1])
        sensitive = any(
            is_sensitive_variable(value.split("=", 1)[0])
            for value, _ in assignments
            if value
        )
        return ParsedCommand(
            executable="",
            # With a redirect (> /etc/passwd) it is evaluated like a
            # command, so the redirect check runs; so is a sensitive
            # assignment, which then gets no decision
            group=None if redirects or sensitive else [],
            sensitive_assignment=sensitive,
            redirects=redirects,
            process_substitutions=substitutions,
            original=ctx.original,
            pos=pos,
        )

    @staticmethod
    def simple_command(
        words: List[str],
        assignments: List[Tuple[Optional[str], bool]],
        redirects: List[Tuple[str, str]],
        substitutions: List[ParsedCommand],
        expanded_words: List[str],
        ctx: _Context,
        pos: Optional[Tuple[int, int]],
    ) -> ParsedCommand:
        # First part is the executable
        executable = words[0]
        remaining = words[1:]
        _track_assignments(executable, remaining, expanded_words, ctx)

        # Determine subcommand, arguments, flags, options
        subcommand = None
        arguments: List[str] = []
        flags = []
        options: Dict[str, str] = {}
        # Earlier values of an option given again: a dict keeps only the last
        # one, so "cat -n ~/.ssh/id_rsa -n README.md" would hide the key
        repeated_options: Dict[str, List[str]] = {}

        def set_option(key: str, value: str) -> None:
            if key in options:
                repeated_options.setdefault(key, []).append(options[key])
            options[key] = value

        i = 0
        while i < len(remaining):
            part = remaining[i]
            if part.startswith("-"):
                if "=" in part:
                    # An option with its value (--key=value)
                    key, value = part.split("=", 1)
                    set_option(key, value)
                    # --directory=$HOME: policies see only the value
                    if part in expanded_words:
                        expanded_words.append(value)
                elif i + 1 < len(remaining) and not remaining[i + 1].startswith("-"):
                    # The next part is the value of this option
                    set_option(part, remaining[i + 1])
                    i += 1
                else:
                    flags.append(part)
            elif (
                not subcommand
                and not arguments
                and _is_likely_subcommand(executable, part)
            ):
                # The first positional argument may be a subcommand
                subcommand = part
            else:
                arguments.append(part)
            i += 1

        prefix_names = {value.split("=", 1)[0] for value, _ in assignments if value}
        return ParsedCommand(
            executable=executable,
            subcommand=subcommand,
            arguments=arguments,
            flags=flags,
            options=options,
            repeated_options=repeated_options,
            redirects=redirects,
            process_substitutions=substitutions,
            expanded_words=expanded_words,
            test_paths=_test_paths(executable, remaining),
            # cd ~ and cd follow $HOME and $CDPATH; a changed one moves it,
            # including one set for this cd alone (CDPATH=/ cd etc)
            location_unknown_after=executable == "cd"
            and (
                ctx.in_compound
                or "HOME" in ctx.env
                or "CDPATH" in ctx.env
                or bool({"HOME", "CDPATH"} & prefix_names)
            ),
            sensitive_assignment=any(map(is_sensitive_variable, prefix_names)),
            original=ctx.original,
            pos=pos,
        )


class BashCommandParser:
    """Parser for bash commands using the tree-sitter-bash AST.

    Handles:
    - Simple commands (git add file.txt)
    - Pipes (cat file.txt | grep pattern)
    - Logical operators (cmd1 && cmd2, cmd1 || cmd2, cmd1 ; cmd2)
    - Redirects (>, >>, <)
    - Flags and options (--flag, -f, --option=value, -o value)
    - Command substitution ($(cmd), `cmd`), as commands of their own
    - for, while, until, if, subshells and brace groups, flattened into the
      statements they run
    - Variables assigned earlier in the command ($X after X=value)

    Does NOT handle (returns ParseError):
    - case, functions, arithmetic expansion
    - Redirects on compound commands
    - Command substitution in here-documents
    """

    @classmethod
    def parse(cls, command: str) -> ParsedCommand:
        """Parse a bash command string into structured components.

        Args:
            command: The bash command string to parse

        Returns:
            ParsedCommand for the first statement; every later statement is
            in its .chained list, in the order the shell runs them

        Raises:
            ParseError: If command is too complex or invalid syntax
        """
        if not command or not command.strip():
            raise ParseError("Empty command")

        parse = _Parse()
        text, origin = _cut_heredocs(command, parse.heredocs)
        tree = _parser().parse(text.encode("utf-8"))
        root = tree.root_node
        if root.has_error:
            raise ParseError("Command too complex for policy validation: syntax error")

        ctx = _Context(
            source=_Source(command, text, origin), env={}, budget=[MAX_STATEMENTS]
        )
        # Every line runs, so every line is chained, as if joined with ";"
        statements = parse.sequence(root.children, ctx, top_level=True)
        return parse.sequence_node(statements, command)
