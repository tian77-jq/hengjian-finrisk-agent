import sys, socket
print("MOD SITE", sys.modules.get("sitecustomize"))
print("MOD GAI", socket.getaddrinfo.__module__, getattr(socket.getaddrinfo, "__name__", ""))
