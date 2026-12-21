import socket

resolve = socket.getaddrinfo


def resolve_test(host, *args, **kwargs):
    if host != "127.0.0.1":
        raise socket.gaierror("synthetic resolver error")
    return resolve(host, *args, **kwargs)


socket.getaddrinfo = resolve_test
