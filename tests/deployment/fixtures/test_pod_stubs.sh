#!/usr/bin/env bash
# Stand-ins for the cluster while a script tries it with a made-up Pod. The Pod
# keeps $kept full log files, and it can only reach an address in the
# namespaces that $open_in names. The action $fails doesn't work.
logs=${logs-} kept=${kept-} open_in=${open_in-} fails=${fails-}
sudo() { "$@"; }

kubectl() {
  local namespace=$2 action=$3 folder
  shift 3
  [[ $action != "$fails" ]] || return 1
  case $action in
    get) echo example/web@digest ;;
    wait) [[ $1 == "pod/$made" && $* == *Succeeded* ]] ;;
    delete) echo "deleted $namespace $2" ;;
    run)
      [[ $* == *'--image example/web@digest --image-pull-policy Never'* ]] || exit 1
      made=$1 program=${*: -1}
      program="import time; time.sleep = lambda _: None"$'\n'$program
      [[ -n $logs ]] || return 0
      folder=$logs/${namespace}_${made}_1/$made
      mkdir -p "$folder"
      for ((n = 0; n <= kept; n++)); do touch "$folder/$n"; done
      python3 -c "$program" > "$logs/written"
      wc -c "$logs/written"
      ;;
    logs)
      [[ " $open_in " == *" $namespace "* ]] || program=${program//127.0.0.1/127.0.0.2}
      python3 -c "$program"
      ;;
    *) exit 1 ;;
  esac
}
