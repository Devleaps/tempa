// The tree-sitter-bash port of the server's parser (TEMPA-123b). The parity corpus checks every tree against the
// server (policy-parity.test.ts, with the module); these hold the workarounds without it, on every Node in CI.
import { describe, expect, it } from "vitest";

import { bashParser } from "../src/policy/grammar.js";
import { ParseError, parseCommand } from "../src/policy/parser.js";

const parse = async (command: string) => parseCommand(await bashParser(), command);

describe("the bash parser", () => {
  it("reads executable, subcommand, flags, options and arguments as the server does", async () => {
    expect(await parse("git commit -m 'fix it' file.txt --amend")).toMatchObject({
      executable: "git",
      subcommand: "commit",
      options: { "-m": "fix it" },
      flags: ["--amend"],
      arguments: ["file.txt"],
    });
    // A flag takes the next word as its value, as on the server
    expect((await parse("git commit --amend file.txt")).options).toEqual({ "--amend": "file.txt" });
  });

  it("keeps a redirect after a here-document (cat << EOF > /etc/profile)", async () => {
    const parsed = await parse("cat << EOF > /etc/profile\nexport X=1\nEOF");
    expect(parsed.redirects).toEqual([
      ["<<", "EOF"],
      [">", "/etc/profile"],
    ]);
  });

  it("gives a redirect after && to the command on its right, as bash does", async () => {
    const parsed = await parse("cd /etc && echo x > hosts");
    expect(parsed.redirects).toEqual([]);
    expect(parsed.chained[0]).toMatchObject({ executable: "echo", redirects: [[">", "hosts"]] });
  });

  it("treats $'…' as an unknown value, never decoded", async () => {
    const parsed = await parse("cat $'\\x2fetc/passwd'");
    expect(parsed.arguments).toEqual(["$x2fetc/passwd"]); // bashlex's reading: $ and the text without backslashes
    expect(parsed.expanded_words).toEqual(parsed.arguments);
  });

  it("follows known variables and marks unknown ones as expanded", async () => {
    expect((await parse("D=src; cat $D/x")).chained[0]?.arguments).toEqual(["src/x"]);
    expect((await parse("cat $UNKNOWN/x")).expanded_words).toEqual(["$UNKNOWN/x"]);
  });

  it("rejects what the server rejects, so no policy decides it", async () => {
    for (const command of [
      "",
      "   ",
      "case x in a) ls;; esac",
      "f() { ls; }",
      "echo $((1+2))",
      "cat << EOF\nx",
    ]) {
      await expect(parse(command)).rejects.toThrow(ParseError);
    }
    await expect(parse("cat << EOF\n$(id)\nEOF")).rejects.toThrow(/here-document/);
  });
});
