#!/usr/bin/env python3
"""Install global entrypoints or project-local workflow instructions, scaffold starter tooling
and report the local toolchain; never creates or runs Unity."""
import argparse
import hashlib
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
STATE = '.unity-workflow/installation.json'
BEGIN = b'<!-- unity-ai-workflow:begin -->'
END = b'<!-- unity-ai-workflow:end -->'
CLIENTS = {'codex': '.agents/skills', 'claude': '.claude/skills'}
EXCLUDED = {'.git', 'bin', 'obj', '__pycache__', '.DS_Store', 'node_modules'}


class InstallError(Exception):
    pass


def digest(data):
    # Git/editor line-ending conversion must not look like a policy edit.
    # Keep binary content byte-exact; normalize only UTF-8 text without NULs.
    try:
        data.decode('utf-8')
        if b'\0' not in data:
            data = data.replace(b'\r\n', b'\n')
    except UnicodeDecodeError:
        pass
    return hashlib.sha256(data).hexdigest()


def safe_path(root, relative):
    parts = PurePosixPath(relative).parts
    if not parts or '\\' in relative or ':' in relative or any(p in ('..', '.') for p in parts) or relative.startswith('/'):
        raise InstallError(f'Invalid managed path: {relative}')
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise InstallError(f'Symlink in managed path: {path}')
        if path.exists() and path != root / relative and not path.is_dir():
            raise InstallError(f'Parent is not a directory: {path}')
    if path.exists() and not path.is_file():
        raise InstallError(f'Managed path is not a file: {path}')
    return path


def read(root, relative):
    path = safe_path(root, relative)
    return path.read_bytes() if path.exists() else None


def block(data):
    data = data or b''
    if not data.count(BEGIN) and not data.count(END):
        return None
    if data.count(BEGIN) != 1 or data.count(END) != 1:
        raise InstallError('Malformed or duplicate workflow markers in instruction file')
    start, end = data.index(BEGIN), data.index(END) + len(END)
    if end <= start:
        raise InstallError('Reversed workflow markers in instruction file')
    return data[start:end]


def merge_block(current, desired):
    current = current or b''
    previous = block(current)
    if previous is not None:
        return current.replace(previous, desired, 1)
    separator = b'' if not current or current.endswith(b'\n\n') else b'\n' if current.endswith(b'\n') else b'\n\n'
    return current + separator + desired + b'\n'


def read_state(root):
    raw = read(root, STATE)
    if raw is None:
        return None
    state = json.loads(raw)
    if state.get('schema') == 2 and state.get('mode') == 'shared':
        raise InstallError('This project uses the linked install layout from kit 0.6. Convert it to copied files first: '
                           'in the game, run python3 .unity-workflow/restore.py --fetch; then, from a kit clone at tag v0.6.0, '
                           'run python3 install.py update --target <game> --mode vendored; then rerun this command.')
    if state.get('schema') != 1 or state.get('kit') != 'unity-ai-workflow':
        raise InstallError('Unsupported installation manifest')
    agents = state.get('agents')
    if not isinstance(agents, list) or not agents or any(a not in CLIENTS for a in agents):
        raise InstallError('Invalid installed clients')
    for category in ('files', 'blocks'):
        if not isinstance(state.get(category), dict):
            raise InstallError(f'Invalid manifest {category}')
        for path, value in state[category].items():
            safe_path(root, path)
            allowed = path in ('AGENTS.md', 'CLAUDE.md') if category == 'blocks' else path.startswith(('docs/standards/', '.agents/skills/unity-', '.claude/skills/unity-'))
            if not allowed or not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
                raise InstallError(f'Invalid manifest entry: {path}')
    if 'AGENTS.md' not in state['blocks'] or ('claude' in agents and 'CLAUDE.md' not in state['blocks']):
        raise InstallError('Installation manifest is missing instruction ownership')
    skills = state.get('skills')
    if not isinstance(skills, list) or not skills or any(not isinstance(s, str) or not re.fullmatch('unity-[a-z0-9-]+', s) for s in skills):
        raise InstallError('Invalid installed skill inventory')
    return state


def payload(source, agents, examples="none"):
    metadata = json.loads((source / 'kit.json').read_text())
    if metadata.get('id') != 'unity-ai-workflow' or not re.fullmatch(r'\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?', metadata.get('version', '')):
        raise InstallError('Invalid kit metadata')
    skills = metadata.get('skills', [])
    if not skills or len(set(skills)) != len(skills) or any(not re.fullmatch('unity-[a-z0-9-]+', s) for s in skills):
        raise InstallError('Invalid skill inventory')
    files = {}

    def copy_tree(folder, destination):
        base = source / folder
        if not base.is_dir() or base.is_symlink():
            raise InstallError(f'Missing/linked source directory: {folder}')
        for p in sorted(base.rglob('*')):
            relative = p.relative_to(base)
            if any(part in EXCLUDED for part in relative.parts) or p.suffix == '.pyc':
                continue
            if p.is_symlink():
                raise InstallError(f'Linked source asset: {p}')
            if p.is_file():
                files[f'{destination}/{relative.as_posix()}'] = p.read_bytes()

    for folder in ('references', 'starter'):
        copy_tree(folder, f'docs/standards/{folder}')
    if examples == 'all':
        copy_tree('examples', 'docs/standards/examples')
    elif examples != 'none':
        raise InstallError('Unknown example pack')
    # Uninstalled examples resolve to this release, never moving main.
    release = metadata.get('release_ref')
    if not isinstance(release, str) or not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', release):
        raise InstallError('Kit requires a pinned release_ref for optional resources')
    base = f'https://github.com/brunocpf/unity-ai-workflow/blob/{release}/'
    for name, content in list(files.items()):
        if not name.endswith('.md'):
            continue
        relative = name.removeprefix('docs/standards/')
        def link(match):
            target = match.group(1)
            if ':' in target or target.startswith('#'):
                return match.group(0)
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(relative), target))
            local = resolved.split('#', 1)[0]
            external = f'docs/standards/{local}' not in files and (source / local).is_file()
            return '](' + base + resolved + ')' if external else match.group(0)
        files[name] = re.sub(r'\]\(([^\s)]+)\)', link, content.decode('utf-8')).encode('utf-8')
    for name in skills:
        entry = source / 'skills' / name / 'SKILL.md'
        if not entry.is_file():
            raise InstallError(f'Missing skill: {name}')
        for agent in agents:
            copy_tree(f'skills/{name}', f'{CLIENTS[agent]}/{name}')
    files['docs/standards/PROJECT-RULES.md'] = files['docs/standards/starter/AGENTS.md']
    blocks = {'AGENTS.md': BEGIN + b'\nRead and apply docs/standards/PROJECT-RULES.md for Unity game work.\nInstallation alone does not authorize project creation or gameplay implementation.\n' + END}
    if 'claude' in agents:
        blocks['CLAUDE.md'] = BEGIN + b'\n@AGENTS.md\n@docs/standards/PROJECT-RULES.md\n' + END
    return metadata, files, blocks


def verify(root):
    state = read_state(root)
    if state is None:
        raise InstallError('Workflow is not installed')
    issues = []
    for category in ('files', 'blocks'):
        for path, expected in state[category].items():
            current = read(root, path)
            if category == 'blocks':
                current = block(current)
            if current is None or digest(current) != expected:
                issues.append(path)
    if issues:
        raise InstallError('Missing or modified managed content:\n' + '\n'.join(issues))
    for agent in state['agents']:
        for name in state['skills']:
            path = f'{CLIENTS[agent]}/{name}/SKILL.md'
            if path not in state['files'] or read(root, path) is None:
                raise InstallError(f'Missing registered skill: {path}')
    for path in ('docs/standards/PROJECT-RULES.md', 'docs/standards/references/adoption.md', 'docs/standards/references/INDEX.md'):
        if path not in state['files']:
            raise InstallError(f'Missing required file: {path}')
    return {'status': 'pass', 'version': state['version'], 'agents': state['agents'], 'skills': state['skills']}


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, temporary = tempfile.mkstemp(prefix='.workflow-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def install(source, root, command, agent=None, dry_run=False, examples=None):
    if root == source or source in root.parents:
        raise InstallError('Install into a game workspace outside the kit checkout')
    old = read_state(root)
    if command == 'update' and old is None:
        raise InstallError('No installation manifest; use install first')
    selected = list(CLIENTS) if agent == 'both' else [agent] if agent else old['agents'] if old else list(CLIENTS)
    agents = sorted(set(selected) | set(old['agents'] if old else []))
    examples = examples or (old.get('examples', 'all') if old else 'none')
    metadata, files, blocks = payload(source, agents, examples)
    snapshots, changes, conflicts = {}, {}, []
    for category, desired in (('files', files), ('blocks', blocks)):
        previous = old[category] if old else {}
        for relative in sorted(set(previous) | set(desired)):
            current = read(root, relative)
            snapshots[relative] = current
            inspected = block(current) if category == 'blocks' else current
            wanted = desired.get(relative)
            if inspected != wanted and inspected is not None and digest(inspected) != previous.get(relative):
                conflicts.append(relative)
                continue
            if inspected is None and relative in previous and wanted is not None:
                conflicts.append(relative)
                continue
            if inspected is not None and wanted is not None and digest(inspected) == digest(wanted):
                output = current
            else:
                output = merge_block(current, wanted) if category == 'blocks' else wanted
            if current != output:
                changes[relative] = output
    if conflicts:
        raise InstallError('Local edits/unmanaged collisions; no files changed. Review and merge or restore these paths before retrying:\n' + '\n'.join(conflicts))
    revision, dirty = None, None
    try:
        git_root = subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--show-toplevel'], stderr=subprocess.DEVNULL, text=True).strip()
        if Path(git_root).resolve() == source.resolve():
            revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], stderr=subprocess.DEVNULL, text=True).strip()
            dirty = bool(subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain'], stderr=subprocess.DEVNULL, text=True).strip())
    except (OSError, subprocess.CalledProcessError):
        pass
    state = {
        'schema': 1, 'kit': metadata['id'], 'version': metadata['version'],
        'source_revision': revision, 'source_dirty': dirty, 'agents': agents, 'skills': metadata['skills'], 'examples': examples,
        'files': {p: digest(d) for p, d in sorted(files.items())},
        'blocks': {p: digest(d) for p, d in sorted(blocks.items())},
    }
    state['payload_sha256'] = digest(json.dumps({'files': state['files'], 'blocks': state['blocks']}, sort_keys=True).encode())
    state_bytes = (json.dumps(state, indent=2, sort_keys=True) + '\n').encode()
    snapshots[STATE] = read(root, STATE)
    if snapshots[STATE] is None or digest(snapshots[STATE]) != digest(state_bytes):
        changes[STATE] = state_bytes
    result = {'operation': command, 'dry_run': dry_run, 'version': state['version'], 'agents': agents, 'changes': {p: 'remove' if d is None else 'write' for p, d in changes.items()}}
    if dry_run or not changes:
        return result
    apply_changes(root, changes, snapshots, '.unity-workflow/install.lock')
    return result


def remove_empty_parents(root, path):
    # Removed managed files must not leave empty kit folders behind.
    parent = path.parent
    while parent != root and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def missing_parents(root, paths):
    # Folders this run creates, deepest first, so a rollback can remove them again.
    created = set()
    for path in paths:
        parent = path.parent
        while parent != root and not parent.exists():
            created.add(parent)
            parent = parent.parent
    return sorted(created, key=lambda p: len(p.parts), reverse=True)


def remove_if_empty(folders):
    for folder in folders:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def apply_changes(root, changes, snapshots, lock_relative):
    lock = safe_path(root, lock_relative)
    created = missing_parents(root, [lock] + [safe_path(root, r) for r in changes])
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise InstallError(f'Another installation is running (or a stale {lock_relative} exists)') from None
    applied = []
    try:
        os.close(fd)
        for relative, original in snapshots.items():
            if read(root, relative) != original:
                raise InstallError(f'File changed during planning: {relative}')
        try:
            for relative, data in changes.items():
                path = safe_path(root, relative)
                if data is None:
                    path.unlink()
                    remove_empty_parents(root, path)
                else:
                    atomic_write(path, data)
                applied.append(relative)
        except Exception:
            for relative in reversed(applied):
                path = safe_path(root, relative)
                if snapshots[relative] is None:
                    path.unlink()
                else:
                    atomic_write(path, snapshots[relative])
            raise
    finally:
        try:
            lock.unlink()
        finally:
            remove_if_empty(created)


# Starter files with a fixed destination (developer-tooling.md, ide.md, code-organization.md).
# Values are installed-starter paths; a trailing '/' copies the folder.
SCAFFOLD = {
    '.editorconfig': '.editorconfig',
    '.gitignore': '.gitignore',
    '.gitattributes': '.gitattributes',
    '.github/pull_request_template.md': '.github/pull_request_template.md',
    'tooling/dotnet/Directory.Build.props': 'Directory.Build.props',
    '.config/dotnet-tools.json': 'hooks/dotnet-tools.json',
    '.husky/task-runner.json': 'hooks/task-runner.json',
    '.husky/pre-commit': 'hooks/pre-commit',
    'tooling/hooks/check_staged.py': 'hooks/check_staged.py',
    '.vscode/settings.json': 'ide/settings.json',
    '.vscode/extensions.json': 'ide/extensions.json',
    '.vscode/tasks.json': 'ide/tasks.json',
    'tooling/ide/owned-projects.json': 'ide/owned-projects.json',
    'tooling/quality/': 'quality/',
}
EXECUTABLE = {'.husky/pre-commit'}
# csharp14 (Unity 7) is what the starter files contain; csharp9 (Unity 6) rewrites them.
PROFILES = {'csharp9': ('language-profiles/csharp9.rsp', '9.0'), 'csharp14': ('csc.rsp', '14.0')}
SCAFFOLD_NEXT = [
    'Replace the Game.* names in tooling/ide/owned-projects.json and tooling/quality/coverage.json with the real assemblies and solutions.',
    'Create tooling/dotnet/Game.sln with the pure projects, then run: dotnet tool restore && dotnet husky install.',
    'Run git lfs install --local once the repository exists.',
    'Rerun scaffold after adding owned asmdefs under Assets/Game; it adds the missing csc.rsp files with the profile in tooling/ide/owned-projects.json.',
    'On Windows, mark the hook executable for Git: git update-index --chmod=+x .husky/pre-commit.',
]
CSHARP9_NEXT = 'Unity 6: pin a .NET 10 SDK in global.json.'
EDITORCONFIG_OVERLAY = 'language-profiles/csharp14.editorconfig'

UNITY7_NEXT = ('Unity 7: remove -analyzerconfig from any existing csc.rsp, and commit the global.json the Editor writes '
               'instead of pinning the SDK by hand.')

# The checker is written as C# 9 with one block namespace; later profiles get the file-scoped form (ORG006).
FILE_SCOPED_STARTERS = ('tooling/quality/CodeOrganization/Program.cs',)


def file_scoped(source):
    """Rewrite a single top-level block namespace as file-scoped, dedenting its body one level."""
    lines = source.decode().split('\n')
    start = next(i for i, line in enumerate(lines) if line.startswith('namespace '))
    end = max(i for i, line in enumerate(lines) if line == '}')
    if lines[start + 1] != '{':
        raise InstallError('Starter namespace layout changed; update file_scoped()')
    body = [line[4:] if line.startswith('    ') else line for line in lines[start + 2:end]]
    return '\n'.join(lines[:start] + [lines[start] + ';', ''] + body + lines[end + 1:]).encode()


def editor_major(root):
    # Unity 7 (7000.x) compiles through MSBuild; None when the project has no Editor version yet.
    raw = read(root, 'ProjectSettings/ProjectVersion.txt')
    match = re.search(rb'^m_EditorVersion: (\d+)\.', raw or b'', re.MULTILINE)
    return int(match.group(1)) if match else None


def project_profile(root):
    # The profile a scaffolded project already uses, so reruns never mix language versions.
    raw = read(root, 'tooling/ide/owned-projects.json')
    if raw is None:
        return None
    try:
        language = json.loads(raw).get('languageVersion')
    except (ValueError, AttributeError):
        raise InstallError('tooling/ide/owned-projects.json is not valid JSON; fix it before scaffolding') from None
    for name, (_, version) in PROFILES.items():
        if version == language:
            return name
    raise InstallError(f'tooling/ide/owned-projects.json uses languageVersion {language!r}, which no profile matches; '
                       'add csc.rsp files by hand (language-profiles.md)')


def scaffold(root, profile=None, dry_run=False):
    """Copy the fixed-destination starter files into the project; never overwrites."""
    if read_state(root) is None:
        raise InstallError('Workflow is not installed; run install first')
    existing = project_profile(root)
    if profile and existing and profile != existing:
        raise InstallError(f'The project uses the {existing} profile (tooling/ide/owned-projects.json); rerun with '
                           f'--profile {existing}, or switch profiles by hand as language-profiles.md describes')
    unity7 = (editor_major(root) or 0) >= 7000
    major = editor_major(root)
    profile = profile or existing or ('csharp9' if major is not None and major < 7000 else 'csharp14')
    starter = root / 'docs/standards/starter'
    rsp, language = PROFILES[profile]
    plan = {}
    for destination, source in SCAFFOLD.items():
        if destination.endswith('/'):
            base = starter / source
            for p in sorted(base.rglob('*')):
                if p.is_file() and not any(part in EXCLUDED for part in p.relative_to(base).parts):
                    plan[destination + p.relative_to(base).as_posix()] = p.read_bytes()
        else:
            plan[destination] = (starter / source).read_bytes()
    if language == '9.0':
        plan['tooling/dotnet/Directory.Build.props'] = plan['tooling/dotnet/Directory.Build.props'].replace(
            b'>14.0</LangVersion>', b'>9.0</LangVersion>')
        plan['tooling/ide/owned-projects.json'] = plan['tooling/ide/owned-projects.json'].replace(
            b'"languageVersion": "14.0"', b'"languageVersion": "9.0"')
    else:
        overlay = (starter / EDITORCONFIG_OVERLAY).read_bytes()
        plan['.editorconfig'] = re.sub(rb'(?m)^csharp_style_namespace_declarations = block_scoped[^\n]*\n', b'',
                                       plan['.editorconfig']) + b'\n' + overlay
        for relative in FILE_SCOPED_STARTERS:
            plan[relative] = file_scoped(plan[relative])
    if unity7:
        # Unity 7 names the root solution after the project folder.
        for relative in ('tooling/quality/coverage.json', '.vscode/settings.json'):
            plan[relative] = plan[relative].replace(b'"Game.slnx"', json.dumps(root.name + '.slnx').encode())
    owned = root / 'Assets/Game'
    for asmdef in sorted(owned.rglob('*.asmdef')) if owned.is_dir() else []:
        options = (starter / rsp).read_bytes()
        if unity7:
            # MSBuild already includes .editorconfig; naming it again fails the compile (CS8700).
            options = b''.join(line for line in options.splitlines(keepends=True)
                               if not line.startswith(b'-analyzerconfig:'))
        plan[(asmdef.parent / 'csc.rsp').relative_to(root).as_posix()] = options

    next_steps = SCAFFOLD_NEXT + ([UNITY7_NEXT] if unity7 else []) + ([CSHARP9_NEXT] if profile == 'csharp9' else [])
    result = {'operation': 'scaffold', 'dry_run': dry_run, 'profile': profile,
              'written': [], 'unchanged': [], 'merge': [], 'failed': {}, 'next_steps': next_steps}
    writes = {}
    # Starter files are independent: report an unusable one and keep going, so a rerun only retries failures.
    for relative, data in plan.items():
        try:
            current = read(root, relative)
        except (OSError, InstallError) as error:
            result['failed'][relative] = str(error)
            continue
        if current is None:
            writes[relative] = data
            result['written'].append(relative)
        elif digest(current) == digest(data):
            result['unchanged'].append(relative)
        else:
            result['merge'].append(relative)  # Existing project file: merge by hand, never replace.
    if not dry_run:
        for relative, data in writes.items():
            try:
                atomic_write(safe_path(root, relative), data)
            except (OSError, InstallError) as error:
                result['written'].remove(relative)
                result['failed'][relative] = str(error)
        # Also repairs an existing hook that lost its executable bit.
        for relative in EXECUTABLE:
            if relative in result['written'] or relative in result['unchanged']:
                try:
                    path = safe_path(root, relative)
                    path.chmod(path.stat().st_mode | 0o755)
                except (OSError, InstallError) as error:
                    if relative in result['written']:
                        result['written'].remove(relative)
                    result['failed'][relative] = str(error)
    return result


def probe(command, timeout=10):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    output = (done.stdout or done.stderr).strip().splitlines()
    return output[0][:200] if done.returncode == 0 and output else None


def reachable(url):
    import ssl
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request(url, method='HEAD'), timeout=5)
        return True
    except Exception as error:
        if isinstance(getattr(error, 'reason', None), ssl.SSLError):
            return 'certificate-error'  # This Python can't verify TLS; the host may well be up.
        # An HTTP error status still proves the host answered.
        return hasattr(error, 'code')


def hub_editor_folders():
    # Default Hub locations plus the custom install location the Hub records.
    folders = [Path('/Applications/Unity/Hub/Editor'), Path('C:/Program Files/Unity/Hub/Editor'), Path.home() / 'Unity/Hub/Editor']
    configs = [Path.home() / 'Library/Application Support/UnityHub', Path.home() / '.config/UnityHub']
    if os.environ.get('APPDATA'):
        configs.append(Path(os.environ['APPDATA']) / 'UnityHub')
    for config in configs:
        try:
            custom = json.loads((config / 'secondaryInstallPath.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(custom, str) and custom:
            folders.append(Path(custom))
    return folders


def hub_editors():
    editors = set()
    for base in hub_editor_folders():
        try:
            editors.update(p.name for p in base.iterdir() if p.is_dir())
        except OSError:
            continue
    return sorted(editors)


def doctor(root=None):
    """Report the local toolchain in one call so agents don't probe it piece by piece."""
    unity = next((c for c in ('unity', str(Path.home() / '.unity/bin/unity'))
                  if probe([c, '--version'])), None)
    editor_env = os.environ.get('UNITY_EDITOR')
    tools = {
        'python': sys.version.split()[0],
        'git': probe(['git', '--version']),
        'git_lfs': probe(['git', 'lfs', 'version']),
        'dotnet': probe(['dotnet', '--version']),
        'unity_cli': probe([unity, '--version']) if unity else None,
        'unity_cli_path': unity,
        'hub_editors': hub_editors(),
        'unity_editor_env': editor_env if editor_env and Path(editor_env).exists() else None,
    }
    network = {host: reachable(f'https://{host}/') for host in ('api.nuget.org', 'github.com', 'packages.unity.com')}
    result = {'operation': 'doctor', 'tools': tools, 'network': network}
    if root is not None:
        try:
            result['installation'] = verify(root)
        except (InstallError, OSError, ValueError) as error:
            result['installation'] = {'status': 'fail', 'error': str(error)}
    gaps = []
    if not tools['unity_cli'] and not tools['hub_editors'] and not tools['unity_editor_env']:
        gaps.append('No Unity CLI or Editor in the standard locations (Unity CLI, Unity Hub folders, UNITY_EDITOR): '
                    'unless the user names an Editor path, write project files directly, skip Editor import/compile/test/build checks '
                    'and list the commands still to run in README.md. Don\'t search the disk for other installs.')
    if not tools['dotnet']:
        gaps.append('No dotnet: skip the pure SDK build, quality check and Husky install; list them in README.md.')
    if not tools['git_lfs']:
        gaps.append('No Git LFS: keep the LFS rules in .gitattributes and note git lfs install --local as a setup step in README.md.')
    if 'certificate-error' in network.values():
        gaps.append('This Python cannot verify TLS certificates (python.org macOS builds need "Install Certificates.command"), '
                    'so the network check is inconclusive; git, dotnet and Unity downloads may still work.')
    if False in network.values():
        gaps.append('Some package hosts did not answer: use versions pinned in the references and lock files, and list the '
                    'downloads still to run in README.md instead of retrying in a loop.')
    result['guidance'] = gaps or ['Toolchain complete: verify setup with the real commands.']
    return result


def assess(source, root, examples=None):
    """Report candidate differences without claiming semantic applicability or writing files."""
    old = read_state(root)
    if old is None:
        raise InstallError('No project installation manifest to assess')
    metadata, files, blocks = payload(source, old['agents'], examples or old.get('examples', 'all'))
    changes = []
    for category, desired in (('files', files), ('blocks', blocks)):
        for path in sorted(set(old[category]) | set(desired)):
            current = read(root, path)
            if category == 'blocks':
                current = block(current)
            actual = digest(current) if current is not None else None
            incoming = digest(desired[path]) if path in desired else None
            previous = old[category].get(path)
            if previous != incoming or actual != previous:
                changes.append({'path': path, 'installed_hash': previous, 'current_hash': actual,
                                'candidate_hash': incoming, 'local_drift': actual != previous,
                                'candidate_change': 'remove' if incoming is None else 'add' if previous is None else 'unchanged' if incoming == previous else 'modify'})
    return {'operation': 'assess', 'installed_version': old['version'], 'candidate_version': metadata['version'],
            'changes': changes, 'writes': 0,
            'note': 'Content differences only. Read the changed files and decide what applies to this project.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['install', 'update', 'assess', 'check', 'scaffold', 'doctor', 'install-global', 'check-global'])
    parser.add_argument('--target', type=Path, help='Game workspace (not the kit checkout)')
    parser.add_argument('--home', type=Path, help='Home directory override for global commands (for isolated tests)')
    parser.add_argument('--agent', choices=['codex', 'claude', 'both'], help='Default: both on install, existing clients on update; selections only add clients')
    parser.add_argument('--examples', choices=['none', 'all'], help='New installs default to none; updates preserve the installed choice')
    parser.add_argument('--dry-run', action='store_true', help='Show the plan without writing files')
    parser.add_argument('--profile', choices=sorted(PROFILES), help='scaffold only: C# language profile (default: the project\'s existing profile, else csharp9)')
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        print('Error: Python 3.9+ is required', file=sys.stderr)
        return 2
    if args.profile and args.command != 'scaffold':
        parser.error('--profile applies only to scaffold')
    try:
        if args.command == 'doctor':
            if args.agent or args.examples or args.dry_run or args.home:
                parser.error('doctor accepts only --target')
            print(json.dumps(doctor(args.target.expanduser().resolve() if args.target else None), indent=2))
            return 0
        if args.command in ('install-global', 'check-global'):
            if args.examples or args.target or (args.command == 'check-global' and (args.agent or args.dry_run)):
                parser.error('Global commands do not accept --target; check-global accepts only --home')
            import global_install
            result = global_install.run(SOURCE, (args.home or Path.home()).expanduser().resolve(), args.command, args.agent, args.dry_run, sys.modules[__name__])
            print(json.dumps(result, indent=2))
            return 0
        if args.target is None:
            parser.error('Project commands require --target')
        if args.home:
            parser.error('--home applies only to global commands')
        root = args.target.expanduser().resolve()
        if args.command == 'check' and (args.agent or args.examples or args.dry_run):
            parser.error('check accepts only --target')
        if args.command == 'scaffold' and (args.agent or args.examples):
            parser.error('scaffold accepts only --target, --profile and --dry-run')
        if args.command == 'assess':
            result = assess(SOURCE, root, args.examples)
        elif args.command == 'scaffold':
            result = scaffold(root, args.profile, args.dry_run)
        elif args.command == 'check':
            result = verify(root)
        else:
            result = install(SOURCE, root, args.command, args.agent, args.dry_run, args.examples)
        print(json.dumps(result, indent=2))
        return 0
    except (InstallError, OSError, ValueError, KeyError, TypeError) as error:
        print(f'Error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
