"""Keeps the PC this project is made on out of what goes to GitHub: its folders, its user name, its name on the
network, its addresses and its time zone.

    python tools/privacy.py pre-push <remote> [<url>]   what git runs before a push (tools/hooks/pre-push): checks
                                                       every file, file name, commit message, author and date the
                                                       push would send
    python tools/privacy.py tree                       every file git tracks, as it is on disk now
    python tools/privacy.py files <file or folder>...  files about to be published (a release's files); a zip (a
                                                       .docx, an .FCStd, a release zip) is checked inside too
    python tools/privacy.py utc [--head | --merge]     gives the commits GitHub doesn't have yet, on the branch
                                                       checked out, the time zone +0000 (the same moments); git runs
                                                       it with --head after each commit (tools/hooks/post-commit)
                                                       and with --merge after a merge (tools/hooks/post-merge)

It looks for
- this PC's home folder however it is written (C:\\Users\\name, C:/Users/name, /c/Users/name, /mnt/c/Users/name,
  backslashes doubled as in JSON, any case), and any other X:\\Users\\<name> except the stand-ins a guide uses (you,
  name, user, username, public, default and the like);
- this PC's name on the network and its IPv4 addresses;
- this PC's time zone in the dates of commits and tags (git writes it beside each time: -0500, say);
- the words in .git/info/private-words, one a line (# starts a note): a person's name, an e-mail address, a folder's
  name, an address. That file is inside the .git folder, so it stays on this PC: git never sends it.
Text a file keeps compressed is read too: what is inside a zip, a PNG's zTXt and iTXt chunks (FreeCAD writes a
picture's full path there) and a PDF's streams.

Anything it finds stops the push (or the build) and says where it is; nothing is sent. To turn it on in a clone:
    git config core.hooksPath tools/hooks
"""
import io
import ipaddress
import os
import re
import socket
import struct
import subprocess
import sys
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SEP = r"[\\/]+"
NAME_END = r"(?![\w.-])"
# a drive the way Windows writes it (C:) or the way Git Bash and WSL do (/c, /mnt/c)
DRIVE = r"(?:(?<![a-z0-9])[a-z]:|(?<![\w.~])/(?:mnt/)?[a-z](?=[\\/]))"
# user folders that guides write as stand-ins, not anyone's own
STAND_INS = ("you", "your-name", "yourname", "your_name", "name", "user", "username", "user-name", "user_name", "public",
             "default", "x", "example", "me", "someone", "administrator", "all")
# PC names too plain to search for
PLAIN_HOSTS = ("localhost", "blitz", "pc", "desktop", "laptop", "computer", "home", "server", "windows")
ZERO = "0" * 40
MOST_SHOWN = 40
ZONE = "this PC's time zone"
# a date in a commit or a tag: "author Name <address> 1796339569 -0500"
DATE_LINE = re.compile(rb"^(author|committer|tagger) .*> -?\d+ ([+-]\d{4})$", re.M)
# what git keeps in .git while a rebase, merge, cherry-pick, revert or bisect is under way
BUSY = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer", "BISECT_LOG")


class Rule:
    def __init__(self, what, pattern, needle, bare=False, mine=False):
        self.what = what
        self.rx = re.compile(pattern, re.I)
        self.brx = re.compile(pattern.encode("utf-8"), re.I)
        self.needle = needle.lower().encode("utf-8")
        self.needle16 = needle.lower().encode("utf-16-le")
        self.word = what.startswith("a word in")
        self.bare = bare  # a plain word, which random bytes can hold by chance
        self.mine = mine  # a mark of this PC itself (its home folder, name or address), checked everywhere


def git(*args, data=None):
    got = subprocess.run(["git", *args], input=data, capture_output=True)
    if got.returncode != 0:
        raise RuntimeError("git " + " ".join(args[:3]) + ": " + got.stderr.decode("utf-8", "replace").strip())
    return got.stdout


def home_rule():
    home = os.path.expanduser("~")
    m = re.match(r"^([A-Za-z]):[\\/]+(.+)$", home)
    if m:
        lead = rf"(?:(?<![a-z0-9]){m.group(1)}:|(?<![\w.~])/(?:mnt/)?{m.group(1)}(?=[\\/]))" + SEP
        rest = m.group(2)
    else:
        lead, rest = r"(?<![\w.~])" + SEP, home
    parts = [p for p in re.split(r"[\\/]+", rest) if p]
    if not parts:
        return None
    return Rule("this PC's home folder", lead + SEP.join(re.escape(p) for p in parts) + NAME_END, parts[-1],
                mine=True)


def other_users_rule():
    skip = "|".join(re.escape(s) for s in STAND_INS)
    return Rule("someone's user folder", DRIVE + SEP + "users" + SEP + rf"(?!(?:{skip}){NAME_END})(?!\.+(?![\w-]))[\w.-]+",
                "users")


def host_rule():
    name = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "").split(".")[0].strip()
    if len(name) < 3 or name.lower() in PLAIN_HOSTS:
        return None
    return Rule("this PC's name", r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", name, bare=True,
                mine=True)


def address_rules():
    found = set()
    try:
        found.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # sends nothing: it only asks which address the PC would use
            found.add(s.getsockname()[0])
    except OSError:
        pass
    rules = []
    for a in sorted(found):
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
            rules.append(Rule("this PC's address on its network", r"(?<![\d.])" + re.escape(a) + r"(?!\d)", a,
                              mine=True))
    return rules


def word_rules():
    try:
        common = git("rev-parse", "--git-common-dir").decode().strip()
    except (RuntimeError, OSError):
        return []
    try:
        with open(os.path.join(os.path.abspath(common), "info", "private-words"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    rules = []
    for line in lines:
        w = line.split("#", 1)[0].strip()
        if len(w) < 2:
            continue
        body = r"(?:\s+|%20)".join(re.escape(p) for p in w.split())
        rules.append(Rule("a word in .git/info/private-words", r"(?<![a-z0-9])" + body + r"(?![a-z0-9])", w.split()[0],
                          bare=True))
    return rules


def rules(words=True):
    out = [r for r in (home_rule(), other_users_rule(), host_rule()) if r] + address_rules()
    return out + (word_rules() if words else [])


def _zone(east_seconds):
    sign = "-" if east_seconds < 0 else "+"
    minutes = abs(int(east_seconds)) // 60
    return f"{sign}{minutes // 60:02d}{minutes % 60:02d}"


def my_zones():
    """This PC's time zone the way git writes it beside a time (-0500), in winter and in summer. +0000 isn't one: it
    says nothing about where a PC is."""
    import datetime
    import time
    zones = {_zone(-time.timezone)}
    if time.daylight:
        zones.add(_zone(-time.altzone))
    now = datetime.datetime.now().astimezone().utcoffset()
    if now is not None:
        zones.add(_zone(now.total_seconds()))
    return zones - {"+0000"}


def _zones_in(body):
    """The time zone beside each date of a commit or a tag: [(whose date, zone)]."""
    head = body.split(b"\n\n", 1)[0]
    return [(m.group(1).decode(), m.group(2).decode()) for m in DATE_LINE.finditer(head)]


def _excerpt(text, start, end):
    a = max(text.rfind("\n", 0, start) + 1, start - 60)
    b = text.find("\n", end)
    b = min(b if b >= 0 else len(text), end + 60)
    return re.sub(r"[^\x20-\x7e\u00a0-\uffff]", ".", text[a:b]).strip()


def _zips_in(data):
    """The zip files inside data, as (start, end, ZipFile): data itself, or one carried inside it (the installer
    carries its payload)."""
    if data[:4] == b"PK\x03\x04":
        try:
            return [(0, len(data), zipfile.ZipFile(io.BytesIO(data)))]
        except (zipfile.BadZipFile, ValueError, struct.error):
            pass
    end = data.rfind(b"PK\x05\x06")
    if end < 0 or len(data) < end + 22:
        return []
    try:
        cd_size, cd_off = struct.unpack("<II", data[end + 12:end + 20])
        start = end - cd_size - cd_off
        stop = end + 22 + struct.unpack("<H", data[end + 20:end + 22])[0]
        if start >= 0:
            return [(start, stop, zipfile.ZipFile(io.BytesIO(data[start:stop])))]
    except (zipfile.BadZipFile, ValueError, struct.error):
        pass
    return []


def _texty(data, start, end):
    """Whether a match in binary data sits in readable text, not in compressed or random bytes, where a short word
    turns up by chance."""
    a, b = start, end
    while a > 0 and 32 <= data[a - 1] < 127:
        a -= 1
    while b < len(data) and 32 <= data[b] < 127:
        b += 1
    return b - a >= (end - start) + 6


def _packed_text(data):
    """Text a file keeps compressed, where a plain search can't see it, as (label, bytes): a PNG's zTXt and iTXt
    chunks (FreeCAD writes the picture's full path in one) and a PDF's streams."""
    out = []
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        i = 8
        while i + 8 <= len(data):
            size, kind = struct.unpack(">I4s", data[i:i + 8])
            body = data[i + 8:i + 8 + size]
            key, _, rest = body.partition(b"\0")
            try:
                if kind == b"zTXt":
                    out.append(("zTXt " + key.decode("latin-1"), zlib.decompress(rest[1:])))
                elif kind == b"iTXt" and rest[:1] == b"\1":
                    out.append(("iTXt " + key.decode("latin-1"), zlib.decompress(rest[2:].split(b"\0", 2)[2])))
            except (zlib.error, IndexError):
                pass
            i += 12 + size
    elif data[:5] == b"%PDF-":
        for n, m in enumerate(re.finditer(rb"stream\r?\n", data), 1):
            end = data.find(b"endstream", m.end())
            if end > 0:
                try:
                    inner = zlib.decompressobj().decompress(data[m.end():end])
                except zlib.error:
                    continue
                if inner:
                    out.append((f"stream {n}", inner))
    return out


def scan(data, where, rule_list, theirs_under=(), depth=0, _inner=""):
    """Where data (a file's bytes) holds something of this PC: a list of (where, what, text)."""
    hits = []
    theirs = any(_inner.startswith(p) for p in theirs_under)
    binary = b"\0" in data
    packed = _packed_text(data) if binary and depth < 3 else []
    zips = _zips_in(data) if binary and depth < 3 else []
    if zips:  # a zip's own bytes are compressed: what is in it is checked file by file below
        blank = bytearray(data)
        for a, b, _ in zips:
            blank[a:b] = bytes(b - a)
        data = bytes(blank)
    low = data.lower()
    text = None
    for r in rule_list:
        if theirs and not r.mine:
            continue
        if r.needle in low:
            if not binary:
                text = text if text is not None else data.decode("utf-8", "replace")
                for m in r.rx.finditer(text):
                    line = text.count("\n", 0, m.start()) + 1
                    hits.append((f"{where}:{line}", r.what, _excerpt(text, m.start(), m.end())))
            else:
                for m in r.brx.finditer(data):
                    if r.bare and not _texty(data, m.start(), m.end()):
                        continue
                    seen = data[max(0, m.start() - 50):m.end() + 50].decode("latin-1")
                    hits.append((where, r.what, re.sub(r"[^\x20-\x7e]", ".", seen)))
        if binary and r.needle16 in low:
            for off in (0, 1):
                wide = data[off:].decode("utf-16-le", "ignore")
                for m in r.rx.finditer(wide):
                    hits.append((where + " (UTF-16)", r.what, _excerpt(wide, m.start(), m.end())))
    for _, _, z in zips:
        for info in z.infolist():
            if info.is_dir():
                continue
            try:
                inner = z.read(info)
            except (zipfile.BadZipFile, NotImplementedError, OSError, EOFError, RuntimeError):
                continue
            hits += scan(inner, f"{where}!{info.filename}", rule_list, theirs_under, depth + 1,
                         (_inner + "!" if _inner else "") + info.filename)
    for label, inner in packed:
        hits += scan(inner, f"{where} ({label})", rule_list, theirs_under, depth + 1, _inner)
    return hits


def check(paths, theirs_under=()):
    """Checks files and folders about to be published. theirs_under: folders (with /, from the top of a folder or a
    zip) of other people's files, such as the Python the installer carries, where only this PC's own marks count
    (its home folder, name and addresses): their builders' user folders and the private words aren't looked for."""
    rule_list = rules()
    hits = []
    for p in paths:
        if os.path.isdir(p):
            for base, _, files in os.walk(p):
                for name in files:
                    full = os.path.join(base, name)
                    rel = os.path.relpath(full, p).replace(os.sep, "/")
                    with open(full, "rb") as f:
                        hits += scan(f.read(), rel, rule_list, theirs_under, _inner=rel)
                    hits += scan(rel.encode("utf-8"), rel + " (its name)", rule_list, theirs_under, _inner=rel)
        elif os.path.isfile(p):
            with open(p, "rb") as f:
                hits += scan(f.read(), os.path.basename(p), rule_list, theirs_under)
    return _unique(hits)


def _unique(hits):
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def report(hits):
    lines = [f"  {w}: {what}: {text}" for w, what, text in hits[:MOST_SHOWN]]
    if len(hits) > MOST_SHOWN:
        lines.append(f"  ... and {len(hits) - MOST_SHOWN} more")
    return "\n".join(lines)


def _objects(shas):
    """(sha, kind, bytes) for each object, read in one go."""
    out = git("cat-file", "--batch", data=("\n".join(shas) + "\n").encode())
    i = 0
    while i < len(out):
        nl = out.index(b"\n", i)
        head = out[i:nl].decode("utf-8", "replace").split()
        if len(head) != 3:
            i = nl + 1
            continue
        size = int(head[2])
        yield head[0], head[1], out[nl + 1:nl + 1 + size]
        i = nl + 1 + size + 1


def pre_push(argv):
    remote = argv[0] if argv else "origin"
    tips, have = [], []
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4 or parts[1] == ZERO:
            continue  # deleting a branch sends nothing
        tips.append(parts[1])
        if parts[3] != ZERO and subprocess.run(["git", "cat-file", "-e", parts[3]], capture_output=True).returncode == 0:
            have.append("^" + parts[3])
    if not tips:
        return 0
    known = ["--not", f"--remotes={remote}"] if not re.search(r"[:/\\]", remote) else ["--not"]
    listed = git("rev-list", "--objects", *tips, *have, *known).decode("utf-8", "replace").splitlines()
    path_of = {}
    for line in listed:
        sha, _, path = line.partition(" ")
        path_of.setdefault(sha, path)
    rule_list = rules()
    zones = my_zones()
    hits = []
    for sha, kind, body in _objects(list(path_of)):
        path = path_of.get(sha, "")
        if kind == "blob":
            hits += scan(body, path or sha[:10], rule_list)
        elif kind == "commit":
            hits += [(f"commit {sha[:10]} (its message or author)", what, text) for _, what, text in scan(body, "", rule_list)]
            hits += [(f"commit {sha[:10]} ({whose} date)", ZONE, zone) for whose, zone in _zones_in(body) if zone in zones]
        elif kind == "tree":
            hits += [(f"a file name in {path or 'the top folder'}", what, text) for _, what, text in scan(body, "", rule_list)]
        elif kind == "tag":
            hits += [(f"tag {sha[:10]}", what, text) for _, what, text in scan(body, "", rule_list)]
            hits += [(f"tag {sha[:10]} (its date)", ZONE, zone) for _, zone in _zones_in(body) if zone in zones]
    hits = _unique(hits)
    if hits:
        text = "The push is stopped: it would send GitHub something of this PC (tools/privacy.py).\n" + report(hits)
        if any(what != ZONE for _, what, _ in hits):
            text += ("\nTake it out (a guide can write C:\\Users\\you), commit again, and push. The words checked "
                     "besides this PC's own marks are in .git/info/private-words.")
        if any(what == ZONE for _, what, _ in hits):
            text += ("\nDates in this PC's time zone: python tools/privacy.py utc gives the commits not pushed yet, on "
                     "the branch checked out, +0000 instead (the same moments); then push again. A tag: make it again "
                     "with TZ=UTC0 in front of git tag.")
        print(text, file=sys.stderr)
        return 1
    return 0


def utc(argv):
    """Gives the commits GitHub doesn't have yet, on the branch checked out, the time zone +0000 in place of this PC's.
    The moments stay the same: only the zone beside each time changes, and so each commit's id. --head: only the commit
    just made (git's post-commit hook); --merge: only a merge commit just made (post-merge). While a rebase, merge or
    cherry-pick is under way it changes nothing: the push check stops what that leaves, and this, run after, mends it."""
    just_made = "--head" in argv or "--merge" in argv
    gitdir = os.path.abspath(git("rev-parse", "--git-dir").decode().strip())
    # git merge keeps its MERGE_HEAD until after the post-merge hook, so for --merge that one means nothing
    busy = [b for b in BUSY if not ("--merge" in argv and b == "MERGE_HEAD")]
    if any(os.path.exists(os.path.join(gitdir, b)) for b in busy):
        if not just_made:
            print("A rebase, merge or cherry-pick is under way here: finish it, then run this again.", file=sys.stderr)
        return 0 if just_made else 1
    try:
        head = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    except RuntimeError:
        return 0  # nothing committed yet
    todo = git("rev-list", "--topo-order", "--reverse", head, "--not", "--remotes").decode().split()
    if just_made:
        todo = [head] if head in todo else []
    if not todo:
        if not just_made:
            print("GitHub has every commit on this branch already: nothing was changed.")
        return 0
    bodies = {sha: body for sha, _, body in _objects(todo)}
    if "--merge" in argv and len(re.findall(rb"^parent ", bodies[head].split(b"\n\n", 1)[0], re.M)) < 2:
        return 0  # a fast-forward: git made no commit
    new = {}
    for sha in todo:  # parents before children, so a child points at its parent's new id
        body = bodies[sha]
        top, sep, rest = body.partition(b"\n\n")
        lines = []
        for line in top.split(b"\n"):
            parent = line[7:].decode() if line.startswith(b"parent ") else None
            if parent and new.get(parent, parent) != parent:
                line = b"parent " + new[parent].encode()
            else:
                m = re.match(rb"^((?:author|committer) .*> -?\d+ )([+-]\d{4})$", line)
                if m and m.group(2) != b"+0000":
                    line = m.group(1) + b"+0000"
            lines.append(line)
        made = b"\n".join(lines) + sep + rest
        if made == body:
            new[sha] = sha
            continue
        if re.search(rb"^gpgsig(?:-sha256)? ", top, re.M):
            print(f"Commit {sha[:10]} is signed, and a new date would break its signature: nothing was changed.",
                  file=sys.stderr)
            return 0 if just_made else 1
        new[sha] = git("hash-object", "-t", "commit", "-w", "--stdin", data=made).decode().strip()
    if new[head] == head:
        if not just_made:
            print("The dates are in +0000 already: nothing was changed.")
        return 0
    git("update-ref", "-m", "privacy.py utc: dates in +0000", "HEAD", new[head], head)
    changed = [s for s in todo if new[s] != s]
    if just_made:
        print(f"The commit's dates now say +0000, not this PC's time zone (the same moments): it is {new[head][:7]} "
              f"now, not {head[:7]}.")
        return 0
    print(f"{len(changed)} commits now have their dates in +0000 (the same moments); the branch is at {new[head][:7]}.")
    others = git("for-each-ref", "--contains", changed[0], "--format=%(refname:short)", "refs/heads/").decode().split()
    if others:
        print("These branches still hold them with the old dates: " + ", ".join(others) + ". Run this on each of them "
              "too, or move them onto this branch.")
    return 0


def tree():
    files = [f for f in git("ls-files", "-z").decode("utf-8", "replace").split("\0") if f]
    rule_list = rules()
    hits = []
    for f in files:
        hits += scan(f.encode("utf-8"), f + " (its name)", rule_list)
        try:
            with open(f, "rb") as fh:
                hits += scan(fh.read(), f, rule_list)
        except OSError:
            continue
    hits = _unique(hits)
    if hits:
        print(f"{len(hits)} places hold something of this PC:\n" + report(hits))
        return 1
    print(f"{len(files)} tracked files: nothing of this PC.")
    return 0


def main(argv):
    if not argv or argv[0] not in ("pre-push", "tree", "files", "utc"):
        print(__doc__)
        return 2
    if argv[0] == "utc":
        try:
            return utc(argv[1:])
        except Exception as e:
            print(f"privacy.py utc couldn't change the dates ({e}).", file=sys.stderr)
            return 1
    try:
        if argv[0] == "pre-push":
            return pre_push(argv[1:])
        if argv[0] == "tree":
            return tree()
        hits = check(argv[1:])
        if hits:
            print(f"{len(hits)} places hold something of this PC:\n" + report(hits))
            return 1
        print("Nothing of this PC.")
        return 0
    except Exception as e:  # a check that can't run must not let the push through
        print(f"The privacy check couldn't run ({e}), so nothing is sent.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
