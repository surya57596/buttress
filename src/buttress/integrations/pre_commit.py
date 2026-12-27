"""Pre-commit integration and hook installer for Buttress.

Provides programmatic configuration generation, hook detection, and safe installation
into local .pre-commit-config.yaml files.
"""

from __future__ import annotations

import re
from pathlib import Path

LOCAL_HOOK_ENTRY_LINES: tuple[str, ...] = (
    "- id: buttress",
    "  name: Buttress Architecture Check",
    "  entry: buttress check",
    "  language: system",
    "  types_or: [python, pyi, toml]",
    "  always_run: true",
    "  pass_filenames: false",
)


def _format_local_hook_snippet(repo_indent: int = 2) -> str:
    repo_prefix = " " * repo_indent
    hook_prefix = " " * (repo_indent + 4)
    lines = [
        f"{repo_prefix}- repo: local",
        f"{repo_prefix}  hooks:",
        *(f"{hook_prefix}{line}" for line in LOCAL_HOOK_ENTRY_LINES),
    ]
    return "\n".join(lines) + "\n"


LOCAL_HOOK_SNIPPET = _format_local_hook_snippet()
DEFAULT_PRE_COMMIT_CONFIG = "repos:\n" + LOCAL_HOOK_SNIPPET

_FLOW_ID_RE = re.compile(
    r"""(?:^|[{,])\s*(?:"id"|'id'|id)\s*:\s*(?:"buttress"|'buttress'|buttress)(?=\s*$|[\s,}])"""
)
_FLOW_ENTRY_RE = re.compile(
    r"""(?:^|[{,])\s*(?:"entry"|'entry'|entry)\s*:\s*"""
    r"""(?:"buttress(?:[ \t][^"]*)?"|'buttress(?:[ \t][^']*)?'|buttress(?:[ \t][^\s,}]*)?)"""
    r"""(?=\s*$|[\s,}])"""
)


_BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*$")


def _advance_quoted(text: str, idx: int) -> int | None:
    """If `text[idx]` opens a YAML quoted string, return index past its closing quote."""
    quote = text[idx]
    if quote not in ("'", '"'):
        return None
    length = len(text)
    pos = idx + 1
    while pos < length:
        ch = text[pos]
        if quote == "'":
            if ch == "'":
                if pos + 1 < length and text[pos + 1] == "'":
                    pos += 2
                    continue
                return pos + 1
        else:
            if ch == "\\":
                pos += 2
                continue
            if ch == '"':
                return pos + 1
        pos += 1
    return length


def _split_yaml_comment(line: str) -> tuple[str, str]:
    """Split a YAML line into `(code_without_comment, comment_text_or_empty)`."""
    idx = 0
    length = len(line)
    while idx < length:
        next_idx = _advance_quoted(line, idx)
        if next_idx is not None:
            idx = next_idx
            continue
        if line[idx] == "#" and (idx == 0 or line[idx - 1] in (" ", "\t")):
            return line[:idx].rstrip(), line[idx:].rstrip()
        idx += 1
    return line.rstrip(), ""


def _strip_yaml_comment(line: str) -> str:
    """Strip an unquoted YAML inline comment from a single line."""
    return _split_yaml_comment(line)[0]


def _unquote_yaml_scalar(raw: str) -> str:
    """Strip whitespace and matching single/double YAML quotes from a scalar value."""
    val = _strip_yaml_comment(raw).strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        inner = val[1:-1]
        return re.sub(r"\\(.)", r"\1", inner)
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def _parse_kv(line: str, *, allow_dash: bool = False) -> tuple[str, str] | None:
    """Parse a single YAML mapping entry into `(unquoted_key, raw_value)`."""
    text = _strip_yaml_comment(line).lstrip(" ")
    if not text or text.startswith("#"):
        return None
    if allow_dash and (text == "-" or text.startswith("- ")):
        text = text[1:].lstrip(" ")
        if not text:
            return None
    if text.startswith(("{", "[")):
        return None

    idx = 0
    length = len(text)
    while idx < length:
        next_idx = _advance_quoted(text, idx)
        if next_idx is not None:
            idx = next_idx
            continue
        if text[idx] == ":" and (idx + 1 == length or text[idx + 1] in (" ", "\t")):
            key = _unquote_yaml_scalar(text[:idx])
            raw_val = text[idx + 1 :].strip()
            return key, raw_val
        idx += 1

    return None


def _is_block_scalar(raw_val: str) -> bool:
    return bool(_BLOCK_SCALAR_RE.match(raw_val.strip()))


def _is_buttress_id_value(raw_val: str) -> bool:
    return _unquote_yaml_scalar(raw_val) == "buttress"


def _is_buttress_entry_value(raw_val: str) -> bool:
    val = _unquote_yaml_scalar(raw_val)
    return val == "buttress" or val.startswith("buttress ") or val.startswith("buttress\t")


def _update_flow_depth(text: str, depth: int) -> int:
    """Track unquoted YAML flow bracket/brace nesting depth across a line."""
    idx = 0
    length = len(text)
    while idx < length:
        next_idx = _advance_quoted(text, idx)
        if next_idx is not None:
            idx = next_idx
            continue
        ch = text[idx]
        if ch in ("[", "{"):
            depth += 1
        elif ch in ("]", "}"):
            depth = max(0, depth - 1)
        idx += 1
    return depth


def _flow_segment_has_buttress_ref(text: str) -> bool:
    """Return True if a flow-style YAML line contains a Buttress id or entry."""
    return bool(_FLOW_ID_RE.search(text) or _FLOW_ENTRY_RE.search(text))


def _has_buttress_reference(content: str) -> bool:
    """Return True if YAML content contains an exact Buttress hook id or entry."""
    flow_depth = 0
    block_scalar_indent: int | None = None
    for line in content.splitlines():
        if block_scalar_indent is not None:
            if not line.strip() or _indent_of(line) > block_scalar_indent:
                continue
            block_scalar_indent = None

        clean = _strip_yaml_comment(line)
        stripped = clean.strip()
        if not stripped:
            continue

        if flow_depth > 0:
            if _flow_segment_has_buttress_ref(clean):
                return True
            flow_depth = _update_flow_depth(clean, flow_depth)
            continue

        if stripped.startswith(("- {", "{")):
            if _flow_segment_has_buttress_ref(stripped):
                return True
            flow_depth = _update_flow_depth(clean, flow_depth)
            continue

        kv = _parse_kv(clean, allow_dash=True)
        if kv is not None:
            key, raw_val = kv
            if _is_block_scalar(raw_val):
                block_scalar_indent = _indent_of(line)
                continue
            if key == "id" and _is_buttress_id_value(raw_val):
                return True
            if key == "entry" and _is_buttress_entry_value(raw_val):
                return True
            if raw_val.startswith(("[", "{")) and _flow_segment_has_buttress_ref(raw_val):
                return True
            flow_depth = _update_flow_depth(raw_val, flow_depth)
        else:
            flow_depth = _update_flow_depth(clean, flow_depth)

    return False


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block_end(lines: list[str], start: int, item_indent: int) -> int:
    """Return exclusive end index of a YAML list-item block starting at `start`."""
    idx = start + 1
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if _indent_of(lines[idx]) <= item_indent:
            break
        idx += 1

    # Exclude trailing blank lines and sibling-level comments so surrounding formatting/comments survive.
    while idx > start + 1:
        prev = lines[idx - 1]
        prev_stripped = prev.strip()
        if not prev_stripped or (prev_stripped.startswith("#") and _indent_of(prev) <= item_indent):
            idx -= 1
        else:
            break
    return idx


def _hook_item_status(hook_lines: list[str]) -> str:
    """Classify a single block-style hook item.

    Returns one of:
        - "buttress": exact `id: buttress` hook in block style (safe to replace/remove).
        - "unsafe": contains a Buttress hook reference in an unsupported shape (e.g. flow
          mapping or custom id with `entry: buttress ...`).
        - "other": unrelated hook.
    """
    first_clean = _strip_yaml_comment(hook_lines[0]).lstrip(" ")
    if first_clean.startswith("- {") or first_clean.startswith("{"):
        return "unsafe" if _flow_segment_has_buttress_ref(first_clean) else "other"

    key_indent: int | None = None
    has_buttress_id = False
    has_buttress_entry = False

    first_kv = _parse_kv(hook_lines[0], allow_dash=True)
    if first_kv is not None:
        key_indent = _indent_of(hook_lines[0]) + 2
        key, raw_val = first_kv
        if key == "id" and _is_buttress_id_value(raw_val):
            has_buttress_id = True
        elif key == "entry" and _is_buttress_entry_value(raw_val):
            has_buttress_entry = True

    flow_depth = _update_flow_depth(first_kv[1], 0) if first_kv is not None else 0
    block_scalar_indent: int | None = (
        _indent_of(hook_lines[0])
        if first_kv is not None and _is_block_scalar(first_kv[1])
        else None
    )
    for line in hook_lines[1:]:
        if block_scalar_indent is not None:
            if not line.strip() or _indent_of(line) > block_scalar_indent:
                continue
            block_scalar_indent = None

        clean = _strip_yaml_comment(line)
        stripped = clean.strip()
        if not stripped:
            continue
        if flow_depth > 0:
            if _flow_segment_has_buttress_ref(clean):
                return "unsafe"
            flow_depth = _update_flow_depth(clean, flow_depth)
            continue

        line_indent = _indent_of(clean)
        if key_indent is None:
            kv = _parse_kv(clean)
            if kv is not None:
                key_indent = line_indent
        if key_indent is not None and line_indent == key_indent:
            kv = _parse_kv(clean)
            if kv is not None:
                key, raw_val = kv
                if _is_block_scalar(raw_val):
                    block_scalar_indent = line_indent
                    continue
                if key == "id" and _is_buttress_id_value(raw_val):
                    has_buttress_id = True
                elif key == "entry" and _is_buttress_entry_value(raw_val):
                    has_buttress_entry = True
                if raw_val.startswith(("[", "{")) and _flow_segment_has_buttress_ref(raw_val):
                    return "unsafe"
                flow_depth = _update_flow_depth(raw_val, flow_depth)
                continue

        flow_depth = _update_flow_depth(clean, flow_depth)

    if has_buttress_id:
        return "buttress"
    if has_buttress_entry:
        return "unsafe"
    return "other"


def _repo_item_header(repo_block: list[str]) -> tuple[str | None, int | None, str, bool]:
    """Return `(repo_value, hooks_line_index, hooks_raw_value, has_extra_keys)` for a `- repo:` block."""
    repo_val: str | None = None
    hooks_idx: int | None = None
    hooks_raw = ""
    has_extra_keys = False
    key_indent: int | None = None

    first_kv = _parse_kv(repo_block[0], allow_dash=True)
    if first_kv is not None:
        key_indent = _indent_of(repo_block[0]) + 2
        if first_kv[0] == "repo":
            repo_val = _unquote_yaml_scalar(first_kv[1])
        elif first_kv[0] != "hooks":
            has_extra_keys = True

    for k in range(1, len(repo_block)):
        clean = _strip_yaml_comment(repo_block[k])
        stripped = clean.strip()
        if not stripped:
            continue
        ind = _indent_of(clean)
        if key_indent is None:
            kv = _parse_kv(clean)
            if kv is not None:
                key_indent = ind
        if key_indent is not None and ind == key_indent:
            kv = _parse_kv(clean)
            if kv is not None:
                if kv[0] == "repo" and repo_val is None:
                    repo_val = _unquote_yaml_scalar(kv[1])
                elif kv[0] == "hooks" and hooks_idx is None:
                    hooks_idx = k
                    hooks_raw = kv[1]
                else:
                    has_extra_keys = True

    return repo_val, hooks_idx, hooks_raw, has_extra_keys


def _extract_dropped_repo_comments(repo_block: list[str], repo_indent: int, hooks_idx: int) -> list[str]:
    """Preserve user comments from a dropped duplicate `repo: local` block at `repo_indent`.

    Placing preserved comments at `repo_indent` keeps the YAML valid and ensures subsequent
    `force=True` runs exclude them from the preceding repo block (byte-for-byte idempotent).
    """
    prefix = " " * repo_indent
    comments: list[str] = []
    block_scalar_indent: int | None = None
    for idx, line in enumerate(repo_block):
        if block_scalar_indent is not None:
            if not line.strip() or _indent_of(line) > block_scalar_indent:
                continue
            block_scalar_indent = None

        clean, comment = _split_yaml_comment(line)
        kv = _parse_kv(clean, allow_dash=(idx == 0))
        if kv is not None and _is_block_scalar(kv[1]):
            block_scalar_indent = _indent_of(line)
            if comment:
                comments.append(f"{prefix}{comment}")
            continue

        if not clean.strip() and comment:
            comments.append(f"{prefix}{comment}")
        elif idx in (0, hooks_idx) and comment:
            comments.append(f"{prefix}{comment}")
    return comments


def _replace_buttress_hook(content: str) -> tuple[str, bool, str | None]:
    """Replace existing Buttress hook entry/entries in-place without duplicating.

    Returns:
        tuple[str, bool, str | None]: (updated content, whether replaced, error message).
    """
    lines = content.splitlines()
    out: list[str] = []
    replaced = False
    i = 0

    # Refuse to rewrite inline/flow-style top-level `repos: [...]` containing a Buttress reference.
    for line in lines:
        clean = _strip_yaml_comment(line)
        kv = _parse_kv(clean)
        if _indent_of(clean) == 0 and kv is not None and kv[0] == "repos" and kv[1].startswith("["):
            if _has_buttress_reference(content):
                return (
                    content,
                    False,
                    "Existing Buttress hook uses inline YAML 'repos:' syntax that cannot be updated safely.",
                )

    while i < len(lines):
        line = lines[i]
        clean = _strip_yaml_comment(line)
        stripped = clean.lstrip(" ")
        indent = _indent_of(line)

        kv = _parse_kv(clean, allow_dash=True)
        is_repo_item = stripped.startswith("- ") and kv is not None and kv[0] == "repo"
        if is_repo_item:
            repo_end = _block_end(lines, i, indent)
            repo_block = lines[i:repo_end]
            repo_val, hooks_idx, hooks_raw, has_extra_keys = _repo_item_header(repo_block)

            if hooks_idx is not None:
                if repo_val != "local":
                    # Never modify external repositories.
                    out.extend(repo_block)
                    i = repo_end
                    continue

                if hooks_raw.startswith("["):
                    # Collect full inline hooks block in case it spans multiple lines.
                    flow_text = hooks_raw
                    depth = _update_flow_depth(hooks_raw, 0)
                    k = hooks_idx + 1
                    while depth > 0 and k < len(repo_block):
                        part = _strip_yaml_comment(repo_block[k])
                        flow_text += "\n" + part
                        depth = _update_flow_depth(part, depth)
                        k += 1
                    if _flow_segment_has_buttress_ref(flow_text):
                        return (
                            content,
                            False,
                            "Existing Buttress hook uses inline YAML 'hooks:' syntax that cannot be updated safely.",
                        )
                    out.extend(repo_block)
                    i = repo_end
                    continue

                hooks_indent = _indent_of(repo_block[hooks_idx])
                hook_ranges: list[tuple[int, int, str, int]] = []
                k = hooks_idx + 1
                while k < len(repo_block):
                    h_clean = _strip_yaml_comment(repo_block[k])
                    hs = h_clean.lstrip(" ")
                    if not hs:
                        k += 1
                        continue
                    hi = _indent_of(h_clean)
                    if hs.startswith("-") and (hs == "-" or hs.startswith("- ")) and hi >= hooks_indent:
                        h_end = _block_end(repo_block, k, hi)
                        status = _hook_item_status(repo_block[k:h_end])
                        hook_ranges.append((k, h_end, status, hi))
                        k = h_end
                    elif hi <= hooks_indent:
                        break
                    else:
                        k += 1

                if any(status == "unsafe" for _, _, status, _ in hook_ranges):
                    return (
                        content,
                        False,
                        "Existing Buttress hook uses an unsupported format or custom hook id that cannot be updated safely.",
                    )

                has_buttress = any(status == "buttress" for _, _, status, _ in hook_ranges)
                if has_buttress:
                    has_non_buttress = any(status == "other" for _, _, status, _ in hook_ranges)
                    if replaced and not has_non_buttress:
                        if has_extra_keys:
                            return (
                                content,
                                False,
                                "Secondary local repository block contains additional configuration that cannot be removed safely.",
                            )
                        # Drop the redundant secondary `repo: local` block while preserving any user comments inside it.
                        out.extend(_extract_dropped_repo_comments(repo_block, indent, hooks_idx))
                        i = repo_end
                        continue

                    pos = 0
                    for h_start, h_end, status, h_indent in hook_ranges:
                        out.extend(repo_block[pos:h_start])
                        if status == "buttress":
                            if not replaced:
                                h_prefix = " " * h_indent
                                out.extend(f"{h_prefix}{entry}" for entry in LOCAL_HOOK_ENTRY_LINES)
                                replaced = True
                        else:
                            out.extend(repo_block[h_start:h_end])
                        pos = h_end
                    out.extend(repo_block[pos:])
                    i = repo_end
                    continue

            out.extend(repo_block)
            i = repo_end
            continue

        out.append(line)
        i += 1

    if not replaced:
        return (
            content,
            False,
            "Existing Buttress hook reference could not be matched to a local 'id: buttress' entry.",
        )
    return "\n".join(out).rstrip() + "\n", True, None


def generate_pre_commit_config() -> str:
    """Generate default standalone .pre-commit-config.yaml configuration."""
    return DEFAULT_PRE_COMMIT_CONFIG


def is_pre_commit_installed(project_root: Path) -> bool:
    """Check if .pre-commit-config.yaml exists and contains a Buttress hook entry."""
    config_file = project_root / ".pre-commit-config.yaml"
    if not config_file.exists():
        return False
    try:
        content = config_file.read_text(encoding="utf-8")
        return _has_buttress_reference(content)
    except OSError:
        return False


def install_pre_commit_hook(
    project_root: Path,
    force: bool = False,
) -> tuple[bool, str]:
    """Install Buttress pre-commit hook into .pre-commit-config.yaml.

    Returns:
        tuple[bool, str]: (Success boolean, human-readable status message).
    """
    config_file = project_root / ".pre-commit-config.yaml"

    if not config_file.exists():
        try:
            config_file.write_text(DEFAULT_PRE_COMMIT_CONFIG, encoding="utf-8")
            return True, f"Created new '{config_file.name}' with Buttress check hook."
        except OSError as exc:
            return False, f"Failed to create '{config_file.name}': {exc}"

    # File exists, check if already installed
    try:
        content = config_file.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"Could not read '{config_file.name}': {exc}"

    if _has_buttress_reference(content):
        if not force:
            return False, f"Buttress hook is already configured in '{config_file.name}'."
        updated_content, replaced, error = _replace_buttress_hook(content)
        if not replaced:
            reason = error or "Unsupported configuration format."
            return False, f"Could not safely update '{config_file.name}': {reason}"
        try:
            config_file.write_text(updated_content, encoding="utf-8")
            return True, f"Successfully updated Buttress hook in '{config_file.name}'."
        except OSError as exc:
            return False, f"Failed to update '{config_file.name}': {exc}"

    lines = content.splitlines()
    for index, line in enumerate(lines):
        if _indent_of(line) != 0:
            continue
        kv = _parse_kv(line)
        if kv is None or kv[0] != "repos":
            continue

        value = kv[1]
        if value:
            if not re.fullmatch(r"\[\s*\]", value):
                return False, "Cannot append to inline 'repos'. Use a block-style list instead."
            # Remove only the empty list, keeping the key and any trailing comment.
            key, _, suffix = line.partition(value)
            lines[index] = key.rstrip() + suffix

        # Follow list items (including unindented ones) up to the next setting.
        end = index + 1
        repo_indent = 2
        while end < len(lines):
            clean = _strip_yaml_comment(lines[end])
            if not clean:
                end += 1
                continue
            if not re.match(r"\s*-(?:\s|$)", clean):
                if _indent_of(clean) > 0:
                    return False, "Expected a block-style list under 'repos'."
                break
            repo_indent = _indent_of(clean)
            end = _block_end(lines, end, repo_indent)

        lines.insert(end, _format_local_hook_snippet(repo_indent).rstrip())
        new_content = "\n".join(lines) + "\n"
        break
    else:
        new_content = content.rstrip() + "\n\n" + DEFAULT_PRE_COMMIT_CONFIG

    try:
        config_file.write_text(new_content, encoding="utf-8")
        return True, f"Successfully added Buttress hook to '{config_file.name}'."
    except OSError as exc:
        return False, f"Failed to update '{config_file.name}': {exc}"
