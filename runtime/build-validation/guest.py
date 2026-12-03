"""Appended to FW05's trusted isolation/bootstrap helpers by the validator."""
def validate_checkout():
    check_isolation()
    job = json.load(sys.stdin)
    os.environ.clear()
    os.environ.update(PATH="/usr/local/bin:/usr/bin:/bin", HOME="/work", TMPDIR="/work",
                      GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    repo = Path("/work/src")
    repo.mkdir()
    os.chdir(repo)
    git("init", "--template=")
    git("index-pack", "--stdin", data=base64.b64decode(job["base_pack"], validate=True))
    base, head = job["base"], job["head"]
    Path(".git/shallow").write_text(base + "\n")
    if head != base:
        git("index-pack", "--stdin", data=base64.b64decode(job["candidate_pack"], validate=True))
        assert git("rev-list","--parents","-n","1",head).decode().strip().split() == [head,base]
    git("checkout","--detach",head)
    patch = base64.b64decode(job["test_patch"], validate=True)
    # When the immutable regression is already present, verify its exact reverse applies.
    try:
        git("apply","-",data=patch)
    except subprocess.CalledProcessError:
        git("apply","--reverse","--check","-",data=patch)
    os.dup2(1,2)
    os.execvpe(job["argv"][0], job["argv"], os.environ)


try:
    validate_checkout()
except Exception:
    sys.exit(125)
