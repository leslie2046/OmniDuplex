"""Materialize only required upstream files; cache verified Git packs, not code checkout."""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

OFFICIAL = "https://github.com/vllm-project/vllm-omni.git"
ALLOWLIST = frozenset(pathlib.Path(__file__).with_name("native-upstream-paths.txt").read_text().splitlines())
PIN = re.compile(r"[0-9a-f]{40}")
PACK = re.compile(r"pack-[0-9a-f]{40}\.(?:pack|idx|rev)")


def git(repo, *args, stdout=None):
    return subprocess.run(["git", "-C", str(repo), *args], stdout=stdout, check=True)


def cache_files(path):
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Invalid pack cache directory")
    files = list(path.iterdir())
    if any(f.is_symlink() or not f.is_file() or not PACK.fullmatch(f.name) for f in files):
        raise ValueError("Unexpected file in pack cache")
    return files


def materialize(pin, root, cache, paths):
    if not PIN.fullmatch(pin) or not paths or not set(paths) <= ALLOWLIST:
        raise ValueError("Invalid upstream pin or requested source path")
    with tempfile.TemporaryDirectory(prefix="od-native-git-") as directory:
        repo = pathlib.Path(directory)
        git(repo, "init", "--bare", "--quiet")
        packs = repo / "objects" / "pack"
        cached = cache_files(cache)
        if cached:
            # Only immutable Git object packs are restored. No cached refs,
            # config, hooks, alternates, checkout or patched files are trusted.
            for f in cached:
                shutil.copyfile(f, packs / f.name)
            (repo / "shallow").write_text(pin + "\n")
        else:
            git(repo, "fetch", "--no-tags", "--depth=1", OFFICIAL, pin + ":refs/heads/pinned")
            git(repo, "repack", "-ad", "--no-write-bitmap-index")
        # Verify actual object content and the complete commit tree before
        # exposing even a cache hit to any patch/test process.
        git(repo, "fsck", "--full", "--no-reflogs", pin)
        git(repo, "cat-file", "-e", pin + "^{commit}")
        for path in paths:
            target = root / "vllm_omni" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                git(repo, "show", pin + ":vllm_omni/" + path, stdout=output)
        if not cached:
            cache.mkdir(parents=True, exist_ok=True)
            for f in cache_files(packs):
                shutil.copyfile(f, cache / f.name)


if __name__ == "__main__":
    pin, root, cache, *paths = sys.argv[1:]
    materialize(pin, pathlib.Path(root), pathlib.Path(cache), paths)
