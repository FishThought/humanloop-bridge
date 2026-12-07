"""Literal command features for compression, not an execution parser or verdict."""
import ast
import ntpath
import re
from urllib.parse import urlsplit

from .signals import digest


def path_key(path, cwd=None):
    if not isinstance(path, str) or not path:
        return None
    path = path.replace("/", "\\")
    if cwd and not ntpath.isabs(path):
        path = ntpath.join(cwd, path)
    return ntpath.normpath(path).casefold()


def command_features(tool, args):
    name = str(tool or "unknown").lower().replace("file/", "")
    path = args.get("path", args.get("file_path", args.get("filePath")))
    command = args.get("command", args.get("cmd", ""))
    command = command if isinstance(command, str) else ""
    cwd_match = re.match(r"\s*(?:cd|Set-Location)(?:\s+-LiteralPath|\s+-Path)?\s+(['\"])(.*?)\1\s*[;\n]", command, re.I | re.S)
    cwd = path_key(cwd_match[2]) if cwd_match else None
    body = command[cwd_match.end():] if cwd_match else command
    body = re.sub(r"(?im)^\s*\$env:[A-Za-z_]\w*\s*=\s*(['\"])[^'\"\r\n]*\1\s*[;\n]?", "", body).strip()
    role, paths, routes, reliable = "opaque", [], [], False
    embedded_role, effect_paths = None, []
    if name in ("write", "write_file", "edit", "multiedit", "apply_patch") and isinstance(path, str):
        role, paths, reliable = "edit", [path_key(path)], True
    elif name in ("read", "read_file", "grep", "glob", "list_dir", "read_image"):
        role, paths, reliable = "inspect", [path_key(path)] if isinstance(path, str) else [], bool(path)
    else:
        # Recognize a literal script invocation after the known wrappers. A display
        # pipeline does not erase the script target, but remains execution-opaque.
        script = re.match(r"(?:&\s*)?(?:python(?:3|\.exe)?|node(?:\.exe)?)\s+(?:-u\s+)?(?:\"([^\"]+\.(?:py|m?js|cjs))\"|'([^']+\.(?:py|m?js|cjs))'|([^\s;|]+\.(?:py|m?js|cjs)))", body, re.I)
        if script:
            role, reliable = "run", True
            paths = [path_key(next(p for p in script.groups() if p), cwd)]
        here = re.search(r"@(['\"])\s*\r?\n(.*?)\r?\n\1@", body, re.S)
        if here:
            try:
                tree = ast.parse(here[2])
                constants = {n.targets[0].id: n.value.value for n in ast.walk(tree)
                             if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                             and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
                calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
                def dotted(n):
                    if isinstance(n, ast.Name): return n.id
                    if isinstance(n, ast.Attribute): return dotted(n.value) + "." + n.attr
                    return ""
                def literal(n):
                    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else constants.get(n.id) if isinstance(n, ast.Name) else None
                network = any(re.search(r"(?:urlopen|\.Request|requests\.(?:get|post|request|Session)|\.request|httpx\.)$", dotted(c.func)) for c in calls)
                opaque_effects = any(re.search(r"^(?:subprocess\.|os\.(?:system|remove|unlink|rmdir)|shutil\.)|\.(?:unlink|rmdir)\b", dotted(c.func)) for c in calls)
                writes = False
                for c in calls:
                    head = dotted(c.func)
                    if head in ("open", "io.open", "glob.glob") and c.args:
                        p = literal(c.args[0])
                        if p: paths.append(path_key(p, cwd))
                        mode = literal(c.args[1]) if len(c.args) > 1 else None
                        writes |= bool(mode and any(x in mode for x in "wa+"))
                    writes |= head.endswith((".write", ".write_text", ".write_bytes"))
                if network:
                    role, reliable = "probe", True
                elif paths and not opaque_effects:
                    role, reliable = ("edit" if writes else "inspect"), True
                for n in ast.walk(tree):
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.match(r"https?://", n.value):
                        routes.append(n.value)
                embedded_role, effect_paths = role, list(paths)
            except (SyntaxError, ValueError, RecursionError):
                pass
            tail = body[here.end():]
            first_line = tail.splitlines()[0] if tail.splitlines() else ""
            if re.match(r"\s*\|\s*(?:Set-Content|Out-File)\b", first_line, re.I):
                output_paths = re.findall(r"[\w./\\-]+\.(?:py|m?js|cjs|json)\b", first_line)
                if output_paths:
                    paths = [path_key(output_paths[-1], cwd)]
                    role = "script_build_run" if re.search(r"(?im)^\s*(?:python(?:3|\.exe)?|node(?:\.exe)?)\s+",tail) else "edit"
                    reliable = True
        if role == "opaque" and re.match(r"(?:Get-Content|Get-ChildItem|Select-String|ls|cat|rg|git\s+(?:status|diff))\b", body, re.I):
            role, reliable = "inspect", True
            paths += [path_key(p, cwd) for p in re.findall(r"[\w./\\*-]+\.(?:py|js|json|txt|md)\b", body)]
        if role == "opaque" and re.search(r"Invoke-WebRequest|Invoke-RestMethod|curl(?:\.exe)?", body, re.I):
            role, reliable = "probe", True
        if role == "probe":
            routes += re.findall(r"https?://[^\s'\"<>`]+", body)
    paths = sorted(set(p for p in paths if p))
    route_keys = []
    for url in routes:
        try:
            u = urlsplit(url.rstrip(");,"))
            template = re.sub(r"/(?:(?:\d+)|(?:[0-9a-f]{16,}))(?=/|$)", "/:id", u.path, flags=re.I)
            route_keys.append(u.scheme + "://" + u.netloc + template)
        except ValueError:
            continue
    route_keys = sorted(set(route_keys))
    # Same directory is a visible workspace experiment batch, NOT a claim that
    # different script names implement the same hypothesis. Member targets survive.
    directory = ntpath.dirname(paths[0]) if paths else cwd
    anchor = directory or ("relative-files" if paths else None)
    if role == "probe":
        key = [role, cwd, route_keys] if route_keys else None
    elif role in ("edit", "run", "script_build_run"):
        key = ["script_iteration", anchor] if anchor else None
    elif role == "inspect":
        key = [role, anchor] if anchor else [role, cwd] if cwd else None
    else:
        key = None
    return dict(compression_role=role, compression_key=digest(key) if reliable and key else None,
                literal_paths=paths, route_families=route_keys, literal_cwd=cwd,
                embedded_role=embedded_role, effect_paths=sorted(set(p for p in effect_paths if p)),
                grouping_basis="literal_workspace_targets_not_full_AST" if reliable else "opaque_no_merge",
                output_filtered=bool(re.search(r"Select-Object\s+-First|\bhead\s", body, re.I)))
