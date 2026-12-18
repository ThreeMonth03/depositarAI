import http.client
import json
import sys

connection = http.client.HTTPConnection("entry", 8080, timeout=5)
connection.request("GET", sys.argv[1], headers=json.loads(sys.argv[2]))
peer = connection.sock.getsockname()[0]
response = connection.getresponse()
print(
    json.dumps(
        {
            "peer": peer,
            "status": response.status,
            "body": response.read(4096).decode(),
        }
    )
)
connection.close()
