"""Config drafts (TEMPA-084): change a tenant's config in Tempa, see what the change does, then publish it.

A **draft** is a working tree in the tenant's config store (`services/config_store.py`) on top of a **base**
version. Every change (put, delete or rename a file) stores the new tree, bumps the draft's `revision` and
runs the validator at once, so its issues are known without publishing. A change that names an older revision
is refused (optimistic concurrency); changes to one draft are serialised by a row lock.

- **Diff** against the base or the live version: per file added, removed or changed with a unified diff for
  text files (size-capped), and a semantic summary of the two validated models (nodes, settings per node,
  assets).
- **Rebase** onto the live version when another publish moved it: a three-way merge per file (base, draft,
  live). A file only one side changed takes that side; a file both changed alike is fine; a file both changed
  differently is a conflict, resolved per file as `draft` or `live`.
- **Publish** goes through the one pipeline (`publish.publish_bundle`) as a `ui` or `mcp` version named after
  the draft. Only for a `managed` tenant (`config_mode`, TEMPA-052 settings), only when the base is still
  live, and only for a valid tree.

The pure parts (`merge3`, `file_diffs`, `semantic_diff`) have no I/O.
"""

import difflib
import io
import tempfile
import uuid
import zipfile
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any, Literal, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.config import Settings
from tempa_api.db.models import ConfigBundle, ConfigDraft, ConfigVersion, Tenant, TenantSecret
from tempa_api.services import (
    approvals,
    config_store,
    notifications,
    policy_tests,
    publish,
    rollouts,
    tenant_secrets,
    tenant_settings,
)
from tempa_api.services.config import live_model, live_version, model_of
from tempa_api.services.config_store import EXECUTABLE, REGULAR, Bundle, BundleError, BundleFile, FileEntry
from tempa_api.services.users import ensure_tenant
from tempa_config import Issue, asset_edit, load_and_validate, policy_edit, tree_edit
from tempa_config.model import ConfigModel
from tempa_config.samples import Sample

MAX_OPEN_DRAFTS = 50
"""Open drafts per tenant; each keeps a tree in the config store."""
MAX_TITLE = 200
MAX_DESCRIPTION = 20_000
PACKS_PREFIX = "packs/"
"""Library packs the tenant subscribed to (TEMPA-118): written only by a subscription, an update or an
unsubscribe, never by a file operation."""
MAX_TEXT_DIFF_INPUT = 256 * 1024
"""A file larger than this (either side) gets no text diff, only its status and sizes."""
MAX_FILE_DIFF = 64 * 1024
"""Characters of one file's unified diff; the rest is cut and the file marked `truncated`."""
MAX_TOTAL_DIFF = 1024 * 1024
"""Characters of all text diffs in one answer."""
ASSET_KINDS = ("standard", "skill", "command", "agent", "mcp", "bundle")
ROLLOUT_ACTIVE = (
    "a staged rollout is active (TEMPA-091): promote it to every node or abort it before publishing "
    "another draft"
)

Resolution = Literal["draft", "live"]


def content_refusal(what: str) -> str:
    """Why someone with `config.edit_content` and not `config.edit` (a standards owner, TEMPA-280) may not
    make a change: `what` is what they tried."""
    return (
        f"You may change only standards, skills, commands and subagents in a draft, not {what}. Ask a "
        "platform owner to make that change."
    )


class DraftError(Exception):
    """A request about a draft that cannot be done: the HTTP status, the message, and extra fields for the
    answer (`action`: what to do next, `revision`, `issues`)."""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# --- validation ---------------------------------------------------------------------------------------------

_validated: OrderedDict[tuple[str, str], tuple[ConfigModel | None, tuple[Issue, ...]]] = OrderedDict()
_validated_lock = Lock()
VALIDATION_CACHE = 16


def validate(tenant_id: str, bundle: Bundle) -> tuple[ConfigModel | None, list[Issue]]:
    """The validator on the bundle (written to a scratch folder), as for a publish: the model when it has no
    errors, and the issues. The config's tenant id must be `tenant_id`. Cached per tenant and bundle id (a
    bundle's content never changes), so a diff or preview right after an edit does not validate again. The
    model is shared: read it, never change it."""
    key = (tenant_id, bundle.id)
    with _validated_lock:
        hit = _validated.get(key)
        if hit is not None:
            _validated.move_to_end(key)
            return hit[0], list(hit[1])
    with tempfile.TemporaryDirectory(prefix="tempa-draft-") as tmp:
        root = Path(tmp) / "config"
        root.mkdir()
        config_store.materialise(bundle, root)
        model, issues = load_and_validate(root)
    if model is not None and model.tenant.id != tenant_id:
        issues.append(Issue("tenant.yaml", None, f"tenant id must be '{tenant_id}' for this config"))
        model = None
    with _validated_lock:
        _validated[key] = (model, tuple(issues))
        while len(_validated) > VALIDATION_CACHE:
            _validated.popitem(last=False)
    return model, issues


def issue_json(issue: Issue) -> dict[str, Any]:
    return {"file": issue.file, "line": issue.line, "message": issue.message, "level": issue.level}


def _errors(issues: Iterable[Mapping[str, Any]]) -> int:
    return sum(1 for i in issues if i.get("level", "error") == "error")


# --- loading ------------------------------------------------------------------------------------------------


def get(session: Session, tenant_id: str, draft_id: str, *, lock: bool = False) -> ConfigDraft:
    """A draft of `tenant_id` by id (404 otherwise); `lock` takes its row lock for a change."""
    try:
        key = uuid.UUID(draft_id)
    except ValueError:
        raise DraftError(404, "no such draft") from None
    query = select(ConfigDraft).where(ConfigDraft.tenant_id == tenant_id, ConfigDraft.id == key)
    draft = session.scalar(query.with_for_update() if lock else query)
    if draft is None:
        raise DraftError(404, "no such draft")
    return draft


def working_bundle(session: Session, draft: ConfigDraft) -> Bundle:
    try:
        return config_store.load(session, draft.tenant_id, draft.bundle_id)
    except KeyError:
        raise DraftError(410, "this draft's files are no longer in the config store") from None


def working_files(session: Session, draft: ConfigDraft) -> list[FileEntry] | None:
    """The draft's paths with blob, mode and size (never the bytes); None when its tree is gone."""
    row = session.get(ConfigBundle, (draft.tenant_id, draft.bundle_id))
    return config_store.files_of(session, row) if row is not None else None


def version_bundle(session: Session, version: ConfigVersion | None) -> Bundle:
    """A version's tree; the empty tree for no version (a tenant that never published)."""
    if version is None:
        return Bundle.of(())
    if version.bundle_id is None:
        raise DraftError(
            409,
            f"config version {version.source_ref} has no files in the config store (it was ingested before "
            "the store existed): publish it again from its source first",
        )
    return config_store.load(session, version.tenant_id, version.bundle_id)


def starter_bundle(tenant: Tenant) -> Bundle:
    """The first tree of a tenant that never published: just a tenant.yaml with its id and name, so the
    draft validates and the Tree tab can add nodes under it."""
    text = tree_edit.dump_file({"id": tenant.id, "name": tenant.name or tenant.id}, tenant=True)
    return Bundle.of([BundleFile("tenant.yaml", text.encode())])


def base_of(session: Session, draft: ConfigDraft) -> ConfigVersion | None:
    return session.get(ConfigVersion, draft.base_version_id) if draft.base_version_id else None


# --- lifecycle ----------------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def draft_key(bundle: Bundle) -> str:
    """The policy evaluator key of a draft's tree (TEMPA-087): one per tree, so a change is never evaluated
    with an older revision's bundles."""
    return f"draft:{bundle.id}"


def _revalidate(session: Session, draft: ConfigDraft, bundle: Bundle) -> None:
    """The validator's issues, and when the tree is valid the bundles' samples.yaml as regression tests
    (TEMPA-087): a sample that fails its expectations is a warning on its line. An MCP url moved off its
    credential's origin is a warning too (TEMPA-220)."""
    model, issues = validate(draft.tenant_id, bundle)
    if model is not None:
        files = {f.path: f.data for f in bundle.files}
        issues = [
            *issues,
            *policy_tests.regressions(model, files, draft_key(bundle)),
            *credential_issues(session, draft.tenant_id, model),
        ]
    draft.valid = model is not None
    draft.issues = [issue_json(i) for i in issues]


def create(
    session: Session,
    tenant_id: str,
    actor: str,
    title: str | None,
    base: ConfigVersion | None,
    *,
    tree: Bundle | None = None,
    origin: Mapping[str, Any] | None = None,
    description: str | None = None,
) -> ConfigDraft:
    """A new open draft on `base` (a published version; None: the tenant has none, and the draft starts from
    a tree with only its tenant.yaml) with the base's tree, or with `tree` (an uploaded package, TEMPA-082,
    or a library pack subscription, TEMPA-118, whose `origin` the draft records). Audited
    `config.draft_create`, or `config.upload` for an upload."""
    upload = origin is not None and origin.get("source") == "upload"
    tenant = ensure_tenant(session, tenant_id)
    open_drafts = session.scalar(
        select(func.count())
        .select_from(ConfigDraft)
        .where(ConfigDraft.tenant_id == tenant_id, ConfigDraft.status == "open")
    )
    if (open_drafts or 0) >= MAX_OPEN_DRAFTS:
        raise DraftError(409, f"this tenant has {MAX_OPEN_DRAFTS} open drafts: publish or discard one first")
    if base is not None and base.status not in ("live", "superseded"):
        raise DraftError(409, f"config version {base.source_ref} was never published: start from another")
    if tree is not None:
        bundle = tree
    elif base is None:
        bundle = starter_bundle(tenant)
    else:
        bundle = version_bundle(session, base)
    config_store.save(session, tenant_id, bundle, actor)
    draft = ConfigDraft(
        tenant_id=tenant_id,
        title=(title or "").strip()[:MAX_TITLE] or f"Draft by {actor}",
        description=(description or "").strip()[:MAX_DESCRIPTION] or None,
        base_version_id=base.id if base is not None else None,
        bundle_id=bundle.id,
        revision=1,
        status="open",
        origin=dict(origin) if origin is not None else None,
        created_by=actor,
        updated_by=actor,
        editors=[actor],
    )
    _revalidate(session, draft, bundle)
    session.add(draft)
    session.flush()
    details: dict[str, Any] = {"title": draft.title, "base": base.source_ref if base is not None else None}
    if upload and origin is not None:
        details |= {k: v for k, v in origin.items() if k != "source"}
        details |= {"files": len(bundle.files), "valid": draft.valid}
    elif origin is not None:
        details["origin"] = dict(origin)
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_UPLOAD if upload else audit.Action.CONFIG_DRAFT_CREATE,
        target=str(draft.id),
        details=details,
    )
    notifications.draft_changed(session, draft)
    session.commit()
    return draft


def editable(session: Session, tenant_id: str, draft_id: str, revision: int | None) -> ConfigDraft:
    """The draft, locked, when it is open and at `revision` (when given): 409 otherwise."""
    draft = get(session, tenant_id, draft_id, lock=True)
    if draft.status != "open":
        raise DraftError(409, f"the draft is {draft.status}; start a new one")
    if revision is not None and revision != draft.revision:
        raise DraftError(
            409,
            f"the draft changed since revision {revision} (it is at {draft.revision} now): "
            "reload it and apply your change again",
            action="reload",
            revision=draft.revision,
        )
    return draft


MAX_AUDITED_PATHS = 20


def _apply(
    session: Session, draft: ConfigDraft, files: Iterable[BundleFile], actor: str, edit: Mapping[str, Any]
) -> ConfigDraft:
    """Store the draft's new tree, bump its revision, validate, audit `config.draft_edit` (what `edit` did:
    the operation, the paths or the structured operations' results), commit."""
    try:
        bundle = Bundle.of(files)
    except BundleError as exc:
        raise DraftError(422, str(exc)) from exc
    config_store.save(session, draft.tenant_id, bundle, actor)
    draft.bundle_id = bundle.id
    draft.revision += 1
    draft.updated_by = actor
    draft.updated_at = _now()
    if actor not in (draft.editors or []):
        draft.editors = [*(draft.editors or []), actor]  # nobody approves a draft they changed (TEMPA-088)
    _revalidate(session, draft, bundle)
    details = {k: list(v)[:MAX_AUDITED_PATHS] if isinstance(v, list) else v for k, v in edit.items()}
    audit.record(
        session,
        tenant_id=draft.tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_DRAFT_EDIT,
        target=str(draft.id),
        details=details | {"revision": draft.revision, "valid": draft.valid},
    )
    notifications.draft_changed(session, draft)
    session.commit()
    return draft


def _files(session: Session, draft: ConfigDraft) -> dict[str, BundleFile]:
    return {f.path: f for f in working_bundle(session, draft).files}


def _checked(path: str) -> str:
    try:
        config_store.check_path(path)
    except BundleError as exc:
        raise DraftError(422, str(exc)) from exc
    if path.startswith(PACKS_PREFIX):
        raise DraftError(
            422,
            f"{path}: files under packs/ come from library pack subscriptions and change only through a pack "
            "update (TEMPA-118); add your own asset outside packs/ under another name",
            action="subscription",
        )
    return path


def put_file(
    session: Session,
    tenant_id: str,
    draft_id: str,
    path: str,
    data: bytes,
    actor: str,
    *,
    executable: bool | None = None,
    revision: int | None = None,
) -> ConfigDraft:
    """Add or replace one file. `executable` None keeps an existing file's mode (a new one is regular)."""
    draft = editable(session, tenant_id, draft_id, revision)
    files = _files(session, draft)
    _checked(path)
    if executable is None:
        mode = files[path].mode if path in files else REGULAR
    else:
        mode = EXECUTABLE if executable else REGULAR
    files[path] = BundleFile(path, data, mode)
    return _apply(session, draft, files.values(), actor, {"op": "put_file", "paths": [path]})


def delete_file(
    session: Session, tenant_id: str, draft_id: str, path: str, actor: str, *, revision: int | None = None
) -> ConfigDraft:
    draft = editable(session, tenant_id, draft_id, revision)
    files = _files(session, draft)
    if files.pop(_checked(path), None) is None:
        raise DraftError(404, "no such file in this draft")
    return _apply(session, draft, files.values(), actor, {"op": "delete_file", "paths": [path]})


def rename_file(
    session: Session,
    tenant_id: str,
    draft_id: str,
    source: str,
    target: str,
    actor: str,
    *,
    revision: int | None = None,
) -> ConfigDraft:
    draft = editable(session, tenant_id, draft_id, revision)
    files = _files(session, draft)
    moved = files.pop(_checked(source), None)
    if moved is None:
        raise DraftError(404, "no such file in this draft")
    if target in files:
        raise DraftError(409, f"{target} exists already in this draft")
    files[_checked(target)] = BundleFile(target, moved.data, moved.mode)
    return _apply(session, draft, files.values(), actor, {"op": "rename_file", "paths": [source, target]})


# --- the tree editor (TEMPA-085) ----------------------------------------------------------------------------


def edit_tree(
    session: Session,
    tenant_id: str,
    draft_id: str,
    operations: Iterable[tree_edit.AnyOperation],
    actor: str,
    *,
    revision: int | None = None,
) -> tuple[ConfigDraft, list[str]]:
    """Apply structured tree operations (`tempa_config.tree_edit`) to the draft as one change: one new
    revision, validated like any file change. An operation that cannot be done refuses them all (its status
    and message). Operations that change nothing (a move to where the node is) leave the revision as it is."""
    return _edit(
        session,
        tenant_id,
        draft_id,
        actor,
        revision,
        "tree",
        lambda files: tree_edit.apply(files, operations),
    )


class _Edited(Protocol):
    files: dict[str, bytes]
    done: list[str]
    moved: dict[str, str]


def _edit(
    session: Session,
    tenant_id: str,
    draft_id: str,
    actor: str,
    revision: int | None,
    kind: str,
    change: Callable[[dict[str, bytes]], _Edited],
    only: Callable[[str], bool] | None = None,
) -> tuple[ConfigDraft, list[str]]:
    """Structured operations on the draft's files as one change (`kind`: the tree's, the assets' or the
    policies'): one new revision, validated like any file change; nothing stored (or audited) when nothing
    changed. An `EditError` refuses them all, and so does (403) a change to a file `only` does not allow."""
    draft = editable(session, tenant_id, draft_id, revision)
    files = _files(session, draft)
    before = {path: f.data for path, f in files.items()}
    try:
        result = change(before)
    except tree_edit.EditError as exc:
        extra = {"action": exc.action} if exc.action else {}
        raise DraftError(exc.status, exc.message, **extra) from exc
    if result.files == before:
        session.commit()  # releases the row lock; nothing to store
        return draft, result.done

    def mode(path: str) -> str:
        source = files.get(path) or files.get(result.moved.get(path, ""))
        return source.mode if source is not None else REGULAR

    tree = [BundleFile(path, data, mode(path)) for path, data in result.files.items()]
    changed = sorted(p for p in before.keys() | result.files.keys() if before.get(p) != result.files.get(p))
    outside = [p for p in changed if only is not None and not only(p)]
    if outside:
        raise DraftError(
            403, content_refusal(f"the node settings or other files it also changes ({outside[0]})")
        )
    edit = {"op": kind, "done": list(result.done), "paths": changed}
    return _apply(session, draft, tree, actor, edit), result.done


# --- the asset editors (TEMPA-086) --------------------------------------------------------------------------


def edit_assets(
    session: Session,
    tenant_id: str,
    draft_id: str,
    operations: Iterable[asset_edit.AnyAssetOperation],
    actor: str,
    *,
    revision: int | None = None,
    content_only: bool = False,
) -> tuple[ConfigDraft, list[str]]:
    """Apply structured asset operations (`tempa_config.asset_edit`) to the draft as one change, like
    `edit_tree`. `content_only` (TEMPA-280): refused when it changes a file outside the content kinds'
    folders, such as a node's settings that a rename or a forced delete rewrites."""
    return _edit(
        session,
        tenant_id,
        draft_id,
        actor,
        revision,
        "assets",
        lambda files: asset_edit.apply(files, operations),
        asset_edit.content_path if content_only else None,
    )


def _asset_issues(draft: ConfigDraft, asset: Mapping[str, Any]) -> list[dict[str, Any]]:
    folder = asset.get("folder")
    return [
        i
        for i in draft.issues
        if i.get("file") == asset["path"]
        or (folder and (i.get("file") == folder or str(i.get("file")).startswith(f"{folder}/")))
    ]


def assets_of(session: Session, draft: ConfigDraft, kind: str | None = None) -> dict[str, Any]:
    """The draft's assets for the editors: per asset its files, library pack, description, the nodes whose
    settings name it and the validator's issues in its files; the kinds with their layout and form schema."""
    files = {f.path: f.data for f in working_bundle(session, draft).files}
    listed = asset_edit.list_assets(files)
    assets = [a for a in listed["assets"] if kind is None or a["kind"] == kind]
    return {
        "draft": str(draft.id),
        "revision": draft.revision,
        "valid": draft.valid,
        "references": listed["references"],
        "kinds": asset_edit.kinds_json(),
        "assets": [a | {"issues": _asset_issues(draft, a)} for a in assets],
    }


def asset_of(session: Session, draft: ConfigDraft, kind: str, name: str) -> dict[str, Any]:
    """One asset for its editor (`asset_edit.get_asset`) with the validator's issues in its files."""
    files = {f.path: f.data for f in working_bundle(session, draft).files}
    try:
        asset = asset_edit.get_asset(files, kind, name)
    except tree_edit.EditError as exc:
        raise DraftError(exc.status, exc.message) from exc
    return asset | {"revision": draft.revision, "issues": _asset_issues(draft, asset)}


# --- the policy editor (TEMPA-087) --------------------------------------------------------------------------


def edit_policies(
    session: Session,
    tenant_id: str,
    draft_id: str,
    operations: Iterable[policy_edit.AnyPolicyOperation],
    actor: str,
    *,
    revision: int | None = None,
) -> tuple[ConfigDraft, list[str]]:
    """Apply structured policy bundle operations (`tempa_config.policy_edit`) to the draft as one change,
    like `edit_tree`."""
    return _edit(
        session,
        tenant_id,
        draft_id,
        actor,
        revision,
        "policies",
        lambda files: policy_edit.apply(files, operations),
    )


def _in(folder: str, issue: Mapping[str, Any]) -> bool:
    file = str(issue.get("file"))
    return file == folder or file.startswith(f"{folder}/")


def policies_of(session: Session, draft: ConfigDraft) -> dict[str, Any]:
    """The draft's policy bundles for the editor: per bundle its files, library pack, the nodes whose
    `policies` setting names it and the issues in its folder; the issues about the bundles together."""
    files = {f.path: f.data for f in working_bundle(session, draft).files}
    listed = policy_edit.list_bundles(files)
    return {
        "draft": str(draft.id),
        "revision": draft.revision,
        "valid": draft.valid,
        "references": listed["references"],
        "bundles": [
            b | {"issues": [i for i in draft.issues if _in(b["folder"], i)]} for b in listed["bundles"]
        ],
        "issues": [i for i in draft.issues if i.get("file") == policy_edit.POLICIES],
    }


def policy_file_of(session: Session, draft: ConfigDraft, bundle: str, file: str) -> dict[str, Any]:
    """One file of a bundle for the editor, with the issues on it (by line)."""
    files = {f.path: f.data for f in working_bundle(session, draft).files}
    try:
        found = policy_edit.get_file(files, bundle, file)
    except tree_edit.EditError as exc:
        raise DraftError(exc.status, exc.message) from exc
    issues = [i for i in draft.issues if i.get("file") == found["path"]]
    return found | {"revision": draft.revision, "issues": issues}


def run_policy_tests(
    session: Session,
    tenant_id: str,
    draft: ConfigDraft,
    *,
    bundle: str | None,
    node: str | None,
    samples: list[Sample],
    unit_tests: bool,
    saved: bool,
    trace: bool,
) -> dict[str, Any]:
    """The policy test runner (`services/policy_tests`): the bundle's Rego unit tests, and the request's
    samples with the bundle's samples.yaml on the draft next to live. Read-only."""
    tree = working_bundle(session, draft)
    files = {f.path: f.data for f in tree.files}
    if bundle is not None and not any(b.name == bundle for b in policy_edit.scan(files)):
        raise DraftError(404, f"no policy bundle '{bundle}' in this draft")
    model, issues = validate(tenant_id, tree)
    live = live_model(session, tenant_id)
    draft_side = policy_tests.Side(model, draft_key(tree), f"draft:{draft.id}") if model else None
    live_side = policy_tests.Side(live[1], f"live:{live[0].id}", live[0].source_ref) if live else None
    items = [policy_tests.Item(s, bundle, "request", None, None) for s in samples]
    problems: list[Issue] = []
    if saved:
        found, problems = policy_tests.saved_samples(files, bundle)
        items += found
    errors = sum(1 for i in issues if i.level == "error")
    results = policy_tests.run_samples(
        draft_side,
        live_side,
        items,
        node=node,
        trace=trace,
        draft_error=f"the draft has {errors} error(s): fix them to evaluate samples",
    )
    tests = policy_tests.unit_tests(files, bundle) if unit_tests else None
    return {
        "draft": str(draft.id),
        "revision": draft.revision,
        "bundle": bundle,
        "valid": model is not None,
        "live": version_ref(live[0]) if live else None,
        "unit_tests": tests,
        "samples": results,
        "summary": {
            "unit_tests": {k: tests[k] for k in ("status", "passed", "failed")} if tests else None,
            "samples": policy_tests.summary(results),
        },
        "issues": [issue_json(p) for p in problems],
    }


def tree_of(session: Session, tenant_id: str, draft: ConfigDraft) -> dict[str, Any]:
    """The draft's tree as the editor shows it: every node with what its file sets, its children and the
    validator's issues in its file; node files that do not load; the other issues; and the asset names the
    list settings can name (from the validated model, else from the files)."""
    bundle = working_bundle(session, draft)
    files = {f.path: f.data for f in bundle.files}
    try:
        tree = tree_edit.read_tree(files)
    except tree_edit.EditError as exc:
        raise DraftError(exc.status, exc.message, action="files") from exc
    model, _ = validate(tenant_id, bundle)
    by_file: dict[str, list[dict[str, Any]]] = {}
    for issue in draft.issues:
        by_file.setdefault(str(issue.get("file")), []).append(issue)
    node_files = {entry.file for entry in tree.nodes.values()}
    assets = (
        {kind: sorted(model.assets_of(kind)) for kind in ASSET_KINDS}
        if model is not None
        else tree_edit.asset_names(files)
    )
    return {
        "draft": str(draft.id),
        "revision": draft.revision,
        "valid": draft.valid,
        "tenant": tree.tenant.id,
        "default_node": tree.tenant.data.get("default_node"),
        "nodes": [
            tree_edit.node_json(tree, entry) | {"issues": by_file.get(entry.file, [])}
            for entry in tree.nodes.values()
        ],
        "broken": [{"file": file, "message": message} for file, message in tree.broken],
        "issues": [i for file, items in by_file.items() if file not in node_files for i in items],
        "assets": assets,
    }


def discard(
    session: Session, tenant_id: str, draft_id: str, actor: str, *, revision: int | None = None
) -> ConfigDraft:
    """The draft is closed for good (its tree may be garbage collected). Audited."""
    draft = editable(session, tenant_id, draft_id, revision)
    draft.status = "discarded"
    draft.updated_by = actor
    draft.updated_at = _now()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_DRAFT_DISCARD,
        target=str(draft.id),
        details={"title": draft.title, "revision": draft.revision},
    )
    notifications.draft_decided(session, draft, "discarded", actor, "discarded")
    session.commit()
    return draft


# --- publish ------------------------------------------------------------------------------------------------


def upload_origin(draft: ConfigDraft) -> Mapping[str, Any] | None:
    """The uploaded package a draft was made from (TEMPA-082), or None."""
    origin = draft.origin
    return origin if isinstance(origin, dict) and origin.get("source") == "upload" else None


def git_refusal(effective: tenant_settings.Effective) -> str | None:
    """Why a draft of this tenant cannot be published here: its config comes from Git (TEMPA-089 makes the
    publish a pull request). None for a managed tenant."""
    if effective.config_mode != "git":
        return None
    source = effective.config_source
    if isinstance(source, tenant_settings.ConfigSourceSettings):
        repo = source.repo
    elif isinstance(source, tenant_settings.GitSourceSettings):
        repo = source.url
    else:
        repo = "the tenant's config repo"
    return f"this tenant's config comes from Git (config_mode git): publish through a pull request on {repo}"


def blocker(
    draft: ConfigDraft,
    live_id: uuid.UUID | None,
    effective: tenant_settings.Effective,
    rollout_active: bool = False,
    approval: approvals.Status | None = None,
) -> tuple[str, str] | None:
    """What stands between the draft and a publish, as (action, reason), or None: tempa-web shows it next to
    the button, the publish refuses with it."""
    if draft.status != "open":
        return "none", f"the draft is {draft.status}"
    refusal = git_refusal(effective)
    if refusal is not None:
        return "pull_request", refusal
    if rollout_active:
        return "rollout", ROLLOUT_ACTIVE
    if draft.base_version_id != live_id:
        return "rebase", "the draft's base is no longer the live version: rebase it onto live first"
    if not draft.valid:
        return "fix", f"the draft has {_errors(draft.issues)} error(s): fix them first"
    if approval is not None and approval.missing:
        return "approval", (
            f"the draft needs {approval.missing} more approval(s) ({approval.required} in all) from someone "
            f"with config.approve on {approval.level[-1]} or above who did not change it (TEMPA-088)"
        )
    return None


def approval_status(
    session: Session, effective: tenant_settings.Effective, draft: ConfigDraft
) -> approvals.Status:
    """What the draft needs and has in approvals (TEMPA-088), from its semantic diff against live."""
    if effective.publish_approvals is None or draft.status != "open" or not draft.valid:
        return approvals.status(session, effective, draft, None, None, 0)
    tree = working_bundle(session, draft)
    model, _ = validate(draft.tenant_id, tree)
    live = live_version(session, draft.tenant_id)
    old = model_of(live) if live is not None and live.snapshot is not None else None
    semantic = semantic_diff(old, model) if model is not None else None
    files = len(file_diffs(version_bundle(session, live), tree)) if model is not None else 0
    return approvals.status(session, effective, draft, model, semantic, files)


def publish_draft(
    session: Session,
    settings: Settings,
    tenant_id: str,
    draft_id: str,
    actor: str,
    source: Literal["ui", "mcp"],
    *,
    revision: int | None = None,
    canary: Sequence[str] | None = None,
) -> tuple[ConfigDraft, ConfigVersion]:
    """Publish the draft as the live version through `publish_bundle` (source `ui` or `mcp`, or `upload` for a
    draft made from an uploaded package, TEMPA-082; ref the draft id; audited `config.publish`). The tenant's
    row is locked first, so two publishes of one tenant run one after the other and the second sees the
    first's live version.

    With `canary` node ids the version is staged instead (TEMPA-091): valid, not live, and an active rollout
    gives it to those nodes and their subtrees first (`services/rollouts.py`, audited `config.stage`)."""
    live_id = session.execute(
        select(Tenant.live_config_version_id).where(Tenant.id == tenant_id).with_for_update()
    ).scalar()
    draft = editable(session, tenant_id, draft_id, revision)
    effective = tenant_settings.load(session, settings, tenant_id)
    approval = approval_status(session, effective, draft)
    blocked = blocker(draft, live_id, effective, rollouts.active(session, tenant_id) is not None, approval)
    if blocked is not None:
        action, reason = blocked
        if action == "fix":
            raise DraftError(422, reason, action=action, issues=draft.issues)
        raise DraftError(409, reason, action=action)
    bundle = working_bundle(session, draft)
    nodes: list[str] | None = None
    if canary is not None:
        model, _ = validate(tenant_id, bundle)
        if model is None:
            raise DraftError(422, "the draft has errors: fix them first", action="fix", issues=draft.issues)
        nodes = rollouts.check_canary(model, canary)
    draft.status = "published"  # committed with the version by publish_bundle
    draft.updated_by = actor
    draft.updated_at = _now()
    details: dict[str, Any] = {"draft": str(draft.id), "title": draft.title, "revision": draft.revision}
    if effective.publish_approvals is not None:
        details |= approvals.publish_details(approval)
    upload = upload_origin(draft)
    if upload is not None:
        details["upload"] = {k: upload.get(k) for k in ("filename", "sha256", "size", "format")}
    origin = publish.Origin(
        source="upload" if upload is not None else source, ref=str(draft.id), actor=actor, details=details
    )
    result = publish.publish_bundle(session, tenant_id, bundle, origin, live=nodes is None)
    staged = nodes is not None and result.version.status == "valid"
    if not result.published and not staged:
        draft.status = "open"
        session.commit()
        issues = [issue_json(i) for i in result.issues]
        raise DraftError(422, f"the draft has {_errors(issues)} error(s): fix them first", issues=issues)
    draft.published_version_id = result.version.id
    if nodes is not None:
        rollouts.start(session, tenant_id, result.version, nodes, actor, details | {"source": origin.source})
    notifications.draft_decided(
        session, draft, "staged" if nodes is not None else "published", actor, "published"
    )
    session.commit()
    return draft, result.version


# --- rebase -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Conflict:
    path: str
    draft: str
    """How the draft changed the file since the base: added, changed or deleted."""
    live: str
    """How the live version changed it since the base."""

    def json(self) -> dict[str, str]:
        return {"path": self.path, "draft": self.draft, "live": self.live}


def _same(a: BundleFile | None, b: BundleFile | None) -> bool:
    if a is None or b is None:
        return a is b
    return (a.blob, a.mode) == (b.blob, b.mode)


def _change(base: BundleFile | None, side: BundleFile | None) -> str:
    return "added" if base is None else "deleted" if side is None else "changed"


def merge3(
    base: Bundle, draft: Bundle, live: Bundle, resolutions: Mapping[str, Resolution] | None = None
) -> tuple[list[BundleFile], list[Conflict]]:
    """Three-way merge per file: what the draft changed since `base` on top of `live`. A file changed on both
    sides in different ways is a conflict unless `resolutions` says which side wins."""
    chosen = resolutions or {}
    b, d, lv = ({f.path: f for f in x.files} for x in (base, draft, live))
    merged: list[BundleFile] = []
    conflicts: list[Conflict] = []
    for path in sorted(b.keys() | d.keys() | lv.keys()):
        old, mine, theirs = b.get(path), d.get(path), lv.get(path)
        if _same(mine, old) or _same(mine, theirs) or chosen.get(path) == "live" and not _same(theirs, old):
            pick = theirs  # the draft left it alone, did the same as live, or live wins the conflict
        elif _same(theirs, old) or chosen.get(path) == "draft":
            pick = mine  # only the draft changed it, or the draft wins the conflict
        else:
            conflicts.append(Conflict(path, _change(old, mine), _change(old, theirs)))
            continue
        if pick is not None:
            merged.append(pick)
    return merged, conflicts


def rebase(
    session: Session,
    tenant_id: str,
    draft_id: str,
    actor: str,
    *,
    revision: int | None = None,
    resolutions: Mapping[str, Resolution] | None = None,
) -> tuple[ConfigDraft, bool]:
    """Move the draft onto the live version, keeping its changes (`merge3`). (draft, False) when it is on the
    live version already; 409 with the conflicting paths when a file needs a resolution."""
    draft = editable(session, tenant_id, draft_id, revision)
    live = live_version(session, tenant_id)
    if live is None or draft.base_version_id == live.id:
        return draft, False
    merged, conflicts = merge3(
        version_bundle(session, base_of(session, draft)),
        working_bundle(session, draft),
        version_bundle(session, live),
        resolutions,
    )
    if conflicts:
        names = ", ".join(c.path for c in conflicts[:10]) + (" and more" if len(conflicts) > 10 else "")
        raise DraftError(
            409,
            f"{len(conflicts)} file(s) changed both in the draft and in the live version ({names}): rebase "
            "again with a resolution per file, draft or live",
            action="resolve",
            conflicts=[c.json() for c in conflicts],
        )
    draft.base_version_id = live.id
    edit = {"op": "rebase", "onto": live.source_ref, "resolved": sorted(resolutions or {})}
    return _apply(session, draft, merged, actor, edit), True


# --- diff ---------------------------------------------------------------------------------------------------


def _text(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _side(item: BundleFile | None) -> dict[str, Any] | None:
    return {"blob": item.blob, "mode": item.mode, "size": len(item.data)} if item is not None else None


def _unified(path: str, old: BundleFile | None, new: BundleFile | None, a: str, b: str) -> str:
    lines = difflib.unified_diff(
        a.splitlines(keepends=True),
        b.splitlines(keepends=True),
        fromfile=f"a/{path}" if old is not None else "/dev/null",
        tofile=f"b/{path}" if new is not None else "/dev/null",
    )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines
    )


def file_diffs(old: Bundle, new: Bundle) -> list[dict[str, Any]]:
    """Per path that differs: `added`, `removed` or `changed` (content or mode), both sides' blob, mode and
    size, and for text files a unified diff, cut at `MAX_FILE_DIFF` characters per file and `MAX_TOTAL_DIFF`
    in all (`truncated`). Binary files get `binary: true` and no diff."""
    before = {f.path: f for f in old.files}
    after = {f.path: f for f in new.files}
    budget = MAX_TOTAL_DIFF
    out: list[dict[str, Any]] = []
    for path in sorted(before.keys() | after.keys()):
        x, y = before.get(path), after.get(path)
        if _same(x, y):
            continue
        entry: dict[str, Any] = {
            "path": path,
            "status": "added" if x is None else "removed" if y is None else "changed",
            "old": _side(x),
            "new": _side(y),
            "binary": False,
            "truncated": False,
            "diff": None,
        }
        a = _text(x.data) if x is not None else ""
        b = _text(y.data) if y is not None else ""
        if a is None or b is None:
            entry["binary"] = True
        elif x is not None and y is not None and x.blob == y.blob:
            pass  # only the mode changed
        elif max(len(x.data) if x else 0, len(y.data) if y else 0) > MAX_TEXT_DIFF_INPUT or budget <= 0:
            entry["truncated"] = True
        else:
            text = _unified(path, x, y, a, b)
            cap = min(MAX_FILE_DIFF, budget)
            if len(text) > cap:
                text, entry["truncated"] = text[:cap], True
            budget -= len(text)
            entry["diff"] = text
        out.append(entry)
    return out


def _settings(node: Any) -> dict[str, Any]:
    return {key: setting.model_dump(mode="json") for key, setting in node.settings.items()}


def semantic_diff(old: ConfigModel | None, new: ConfigModel) -> dict[str, Any]:
    """What the change means, from the two validated models: nodes added and removed, per remaining node the
    fields and settings that changed, assets added, removed and changed (content hash) per kind, the tenant's
    own fields, and whether the step model changed. `old` None: everything is new."""
    old_nodes = old.nodes if old is not None else {}
    changed: list[dict[str, Any]] = []
    for node_id, node in new.nodes.items():
        before = old_nodes.get(node_id)
        if before is None:
            continue
        fields = [
            f for f in ("name", "kind", "parent", "repos", "groups") if getattr(before, f) != getattr(node, f)
        ]
        was, now = _settings(before), _settings(node)
        settings = {
            "added": sorted(now.keys() - was.keys()),
            "removed": sorted(was.keys() - now.keys()),
            "changed": sorted(k for k in now.keys() & was.keys() if now[k] != was[k]),
        }
        if fields or any(settings.values()):
            changed.append(
                {"node": node_id, "path": node.dotted_path, "fields": fields, "settings": settings}
            )
    assets: dict[str, dict[str, list[str]]] = {}
    for kind in ASSET_KINDS:
        a: dict[str, Any] = old.assets_of(kind) if old is not None else {}
        b: dict[str, Any] = new.assets_of(kind)
        assets[kind] = {
            "added": sorted(b.keys() - a.keys()),
            "removed": sorted(a.keys() - b.keys()),
            "changed": sorted(k for k in a.keys() & b.keys() if a[k].content_hash != b[k].content_hash),
        }
    tenant = (
        [
            f
            for f in ("name", "default_node", "profile_ttl_seconds", "retention_days")
            if getattr(old.tenant, f) != getattr(new.tenant, f)
        ]
        if old is not None
        else []
    )
    old_packs = old.packs if old is not None else {}
    return {
        "nodes": {
            "added": [n for n in new.nodes if n not in old_nodes],
            "removed": [n for n in old_nodes if n not in new.nodes],
            "changed": changed,
        },
        "tenant": tenant,
        "assets": assets,
        "steps_changed": old is not None and old.steps != new.steps,
        # Library packs the config subscribed to (TEMPA-118), by pack id and version.
        "packs": {
            "added": sorted(p for p in new.packs if p not in old_packs),
            "removed": sorted(p for p in old_packs if p not in new.packs),
            "changed": [
                {"pack": p, "from": old_packs[p].version, "to": ref.version}
                for p, ref in sorted(new.packs.items())
                if p in old_packs and old_packs[p].bundle != ref.bundle
            ],
        },
    }


def archive(bundle: Bundle) -> bytes:
    """The tree as a zip (file modes kept, fixed timestamps: the same tree gives the same bytes), for a Git
    tenant to commit what a draft made (TEMPA-118)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
        for item in bundle.files:
            info = zipfile.ZipInfo(item.path, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = (0o100755 if item.mode == EXECUTABLE else 0o100644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(info, item.data)
    return buffer.getvalue()


def version_ref(version: ConfigVersion | None) -> dict[str, Any] | None:
    if version is None:
        return None
    return {
        "id": str(version.id),
        "ref": version.source_ref,
        "source": version.source,
        "status": version.status,
    }


def credential_issues(session: Session, tenant_id: str, model: ConfigModel) -> list[Issue]:
    """A warning for each MCP endpoint whose url is no longer on the origin its stored credential is for
    (TEMPA-220): publishing it is allowed, but MCP sessions refuse the credential until a platform owner sets
    it again for the new address."""
    rows = session.execute(
        select(TenantSecret.name, TenantSecret.allowed_origin).where(
            TenantSecret.tenant_id == tenant_id,
            TenantSecret.kind == "mcp_credential",
            TenantSecret.allowed_origin.is_not(None),
        )
    )
    platform = session.scalar(select(Tenant.platform_settings).where(Tenant.id == tenant_id))
    overrides = tenant_settings.stored_platform(platform).mcp_urls or {}
    issues: list[Issue] = []
    for name, origin in rows:
        endpoint = model.mcp.get(name.split(":", 1)[1])
        if endpoint is None:
            continue
        url = overrides.get(endpoint.name) or endpoint.url
        if tenant_secrets.origin_of(url) != origin:
            issues.append(
                Issue(
                    endpoint.source,
                    None,
                    f"the url of MCP endpoint '{endpoint.name}' is not on {origin}, the address its "
                    f"credential ({name}) is for: MCP sessions refuse it until a platform owner sets the "
                    "credential again for the new address",
                    level="warning",
                )
            )
    return issues


def check(session: Session, tenant_id: str, bundle: Bundle) -> dict[str, Any]:
    """A config tree validated and compared with the live version, without a draft (TEMPA-083: `tempa config
    validate` and `diff` in CI): the issues, and the file and semantic diff. Nothing is stored."""
    version = live_version(session, tenant_id)
    files = file_diffs(version_bundle(session, version), bundle)
    model, issues = validate(tenant_id, bundle)
    if model is not None:
        issues = [*issues, *credential_issues(session, tenant_id, model)]
    old_model = model_of(version) if version is not None and version.snapshot is not None else None
    found = [issue_json(i) for i in issues]
    return {
        "bundle_id": bundle.id,
        "files_count": len(bundle.files),
        "valid": model is not None,
        "errors": _errors(found),
        "issues": found,
        "against": version_ref(version),
        "summary": {s: sum(1 for f in files if f["status"] == s) for s in ("added", "removed", "changed")},
        "files": files,
        "semantic": semantic_diff(old_model, model) if model is not None else None,
    }


def diff(
    session: Session, tenant_id: str, draft: ConfigDraft, against: Literal["base", "live"]
) -> dict[str, Any]:
    """The draft against its base or the live version: files (text diffs) and, when the draft is valid, the
    semantic summary."""
    version = base_of(session, draft) if against == "base" else live_version(session, tenant_id)
    old_bundle = version_bundle(session, version)
    new_bundle = working_bundle(session, draft)
    files = file_diffs(old_bundle, new_bundle)
    model, issues = validate(tenant_id, new_bundle)
    old_model = model_of(version) if version is not None and version.snapshot is not None else None
    return {
        "draft": str(draft.id),
        "revision": draft.revision,
        "against": against,
        "version": version_ref(version),
        "summary": {s: sum(1 for f in files if f["status"] == s) for s in ("added", "removed", "changed")},
        "files": files,
        "valid": model is not None,
        "errors": _errors(issue_json(i) for i in issues),
        "semantic": semantic_diff(old_model, model) if model is not None else None,
    }
