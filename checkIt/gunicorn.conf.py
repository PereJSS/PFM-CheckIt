"""Configuración de gunicorn (la usa start.sh)."""
import os
import socket
import struct

# Segundos sin que el cliente envíe o acepte nada. Con hilos, gunicorn no pone ninguno: un móvil
# que pierde la cobertura a media petición ocupaba un hilo hasta cerrarse la conexión, y con
# cuatro así no respondía nadie. No limita la duración total: una descarga lenta sigue.
# La variable solo existe para los tests (core/tests_web_concurrency.py).
CLIENT_TIMEOUT_SECONDS = int(os.environ.get('CHECKIT_CLIENT_TIMEOUT_SECONDS', '20'))


def when_ready(server):
    # Cada conexión aceptada hereda los plazos (Linux): valen también para las cabeceras
    timeout = struct.pack('ll', CLIENT_TIMEOUT_SECONDS, 0)
    for listener in server.LISTENERS:
        listener.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVTIMEO, timeout)
        listener.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, timeout)
