"""Keep this PC's folders out of the repository (plain Python, run from the repo root).

KiCad netlists, check reports and notes pick up absolute paths, which would put where things are on the PC, and the
Windows account name, on a public repository. This rewrites every tracked text file:

    a path inside this repository       ->  relative to its top (the top itself becomes .)
    a path inside the tools folder      ->  <SN64_TOOLS>\\...   (when the SN64_TOOLS variable is set)
    any other path in the user folder   ->  %USERPROFILE%\\x, "$env:USERPROFILE\\x" in PowerShell scripts (single
                                            quotes become double), $HOME/x in shell scripts and snippets

in each spelling (C:\\x, the JSON-escaped C:\\\\x, C:/x and /c/x). The folders are read from this PC at run time and
are never written into this file. A path left under the user folder (%USERPROFILE%\\Tools\\..., say) still says where
something sits on the PC: it is listed, to be written another way by hand (tools/privacy.py stops it at the push when
its folder is in .git/info/private-words).

  python tools/scrub_local_paths.py            rewrite tracked files in place
  python tools/scrub_local_paths.py --check    list offenders and exit 1
"""
import os
import re
import subprocess
import sys
from pathlib import Path

SEP = r'(?:\\\\|\\|/)+'
END = r'(?![A-Za-z0-9_.-])'
SELF = 'tools/scrub_local_paths.py'


def spelled(folder):
    """A pattern for a folder in each spelling: C:\\a\\b, C:\\\\a\\\\b, C:/a/b and /c/a/b, any case."""
    p = Path(folder).resolve()
    drive = re.escape(p.drive.rstrip(':'))
    lead = r'(?:(?<![A-Za-z0-9_])' + drive + r':|(?<![\w.~])/' + drive + r'(?=[\\/]))'
    return lead + SEP + SEP.join(re.escape(x) for x in p.parts[1:]) + END


ROOT = re.compile('(?i)' + spelled(subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True,
                                                  check=True, text=True).stdout.strip()) + '(' + SEP + ')?')
TOOLS_DIR = os.environ.get('SN64_TOOLS', '')
TOOLS = re.compile('(?i)' + spelled(TOOLS_DIR)) if TOOLS_DIR and os.path.isdir(TOOLS_DIR) else None
NAME = re.escape(Path.home().name)
WIN = re.compile(r'(?i)[A-Za-z]:' + SEP + 'Users' + SEP + NAME + r'(?![A-Za-z0-9_])')
MSYS = re.compile(r'(?i)/[A-Za-z]/Users/' + NAME + r'(?![A-Za-z0-9_])')
PS_QUOTED = re.compile(r"'" + WIN.pattern[4:] + r"([^'$`\"]*)'", re.I)
FIXABLE = [r for r in (ROOT, TOOLS, WIN, MSYS) if r]
# what is left under the user folder: %USERPROFILE%\x, $env:USERPROFILE\x, $HOME/x, ~/x
LEFT = re.compile(r'(?:%USERPROFILE%|\$env:USERPROFILE|\$\{?HOME\}?|(?<![\w.~])~)' + SEP + r'[^\s"\'`<>|;,)]+')


def tracked():
    out = subprocess.run(['git', 'ls-files', '-z'], capture_output=True, check=True).stdout
    return [Path(p.decode('utf-8')) for p in out.split(b'\0') if p]


def scrub(path, text):
    text = ROOT.sub(lambda m: '' if m.group(1) else '.', text)
    if TOOLS:
        text = TOOLS.sub('<SN64_TOOLS>', text)
    suffix = path.suffix.lower()
    if suffix == '.ps1':
        text = PS_QUOTED.sub(lambda m: '"$env:USERPROFILE' + m.group(1) + '"', text)
        text = WIN.sub('$env:USERPROFILE', text)
    elif suffix in ('.sh', '.bash', '.mk') or path.name == 'Makefile':
        text = WIN.sub('$HOME', text)
    else:
        text = WIN.sub('%USERPROFILE%', text)
    return MSYS.sub('$HOME', text)


def main():
    check = '--check' in sys.argv
    bad, left, changed = [], [], []
    for p in tracked():
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if b'\0' in raw[:8192]:
            continue                      # binary
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue
        new = text
        if any(r.search(text) for r in FIXABLE):
            if check:
                bad.append(p)
            else:
                new = scrub(p, text)
                if new != text:
                    p.write_bytes(new.encode('utf-8'))
                    changed.append(p)
                if any(r.search(new) for r in FIXABLE):
                    bad.append(p)
        if p.as_posix() != SELF:
            left += [f'{p.as_posix()}: {m.group(0)}' for m in LEFT.finditer(new)]
    for p in bad:
        print(f'a path of this PC in {p.as_posix()}')
    for line in left:
        print(f'a folder of this PC, to write another way: {line}')
    if not check:
        print(f'scrubbed {len(changed)} file(s)')
    if not bad and not left:
        print('no paths of this PC')
    return 1 if bad or left else 0


if __name__ == '__main__':
    sys.exit(main())
