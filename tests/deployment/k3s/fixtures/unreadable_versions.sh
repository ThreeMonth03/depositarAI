# shellcheck shell=bash
# Helm knows three versions, and can't read the values of the first one. The
# second one, and the release "broken", have no commit.
git() { :; }

sudo() { echo "sudo $*"; }

helm() {
  case "$*" in
    history*)
      printf '%s\n' '[{"revision": 1, "status": "superseded", "updated": "a"},' \
        '{"revision": 2, "status": "superseded", "updated": "b"},' \
        '{"revision": 3, "status": "deployed", "updated": "c"}]'
      ;;
    *"--revision 1 "*) return 1 ;;
    *"--revision 2 "* | *" broken "*) echo '{}' ;;
    *) echo "{\"sourceRevision\": \"${COMMIT_OF_THE_SITE:?}\"}" ;;
  esac
}
