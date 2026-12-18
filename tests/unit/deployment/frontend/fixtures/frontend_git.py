import sys

arguments = sys.argv[1:]
if arguments == ["rev-parse", "HEAD"]:
    print("1" * 40)
elif arguments[:3] == ["diff", "--quiet", "HEAD"]:
    pass
elif arguments == ["archive", "1" * 40]:
    sys.stdout.buffer.write(b"fixture archive\n")
else:
    raise SystemExit("unexpected Git fixture command")
