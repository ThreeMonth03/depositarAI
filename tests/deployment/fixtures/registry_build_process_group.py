import os
import subprocess
import sys

assert sys.argv[1:3] == ["buildx", "bake"]
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
print(os.getpgrp(), flush=True)
child.wait()
