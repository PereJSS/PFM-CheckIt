"""Django de verdad para las pruebas de extremo a extremo: base de datos, fotos, claves de
firma y sello de tiempo nuevos en cada arranque, con cuentas inventadas. No usa db.sqlite3 ni
sale a la red. Lo arranca Playwright: python e2e/backend/server.py <puerto>"""
import asyncio
import datetime
import os
import shutil
import signal
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKIT = HERE.parents[2] / 'checkIt'
sys.path[:0] = [str(HERE), str(CHECKIT)]

PASSWORD = 'e2e-Clave-2026!'


def only_local_network():
    """Cualquier conexión hacia fuera falla: ni R2, ni FreeTSA, ni producción."""
    real = socket.socket.connect

    def connect(self, address):
        if self.family != socket.AF_UNIX and address[0] not in ('127.0.0.1', '::1', 'localhost'):
            raise OSError(f'Las pruebas no salen a la red: {address[0]}')
        return real(self, address)

    socket.socket.connect = connect


def start_tsa(folder):
    """TSA de prueba (RFC 3161) con un certificado que solo vale para este arranque."""
    from asn1crypto import keys, tsp
    from asn1crypto import x509 as asn1_x509
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    from pyhanko.sign.timestamps import DummyTimeStamper

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'TSA de pruebas e2e')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
        .sign(key, hashes.SHA256())
    )
    (folder / 'tsa.crt').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    encoding = serialization.Encoding
    tsa = DummyTimeStamper(
        tsa_cert=asn1_x509.Certificate.load(cert.public_bytes(encoding.DER)),
        tsa_key=keys.PrivateKeyInfo.load(key.private_bytes(
            encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )),
    )

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            query = tsp.TimeStampReq.load(self.rfile.read(int(self.headers['Content-Length'])))
            body = asyncio.run(tsa.async_request_tsa_response(query)).dump()
            self.send_response(200)
            self.send_header('Content-Type', 'application/timestamp-reply')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{server.server_port}/tsr'


def create_data():
    from propiedades.models import PlantillaChecklist, Propiedad
    from users.models import User

    admin = User.objects.create_user(username='e2e_admin', password=PASSWORD, role=User.Role.ADMIN)
    User.objects.create_user(
        username='e2e_operario', password=PASSWORD, role=User.Role.OPERARIO,
        first_name='Operario', last_name='E2E', administrador=admin,
    )
    template = PlantillaChecklist.objects.create(owner=admin, nombre='Básica', por_defecto=True, estructura={
        'estancias': [{'nombre': 'Cocina', 'puntos': [
            {'texto': 'Encimera'}, {'texto': 'Horno', 'requiere_foto': True},
        ]}],
    })
    Propiedad.objects.create(
        owner=admin, nombre='Apartamento E2E', direccion='Calle Inventada 1', plantilla_checklist=template,
    )


def main():
    folder = Path(tempfile.mkdtemp(prefix='checkit-e2e-'))

    def stop(*args):
        shutil.rmtree(folder, ignore_errors=True)
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        only_local_network()
        os.environ.update(E2E_DIR=str(folder), E2E_TSA_URL=start_tsa(folder), DJANGO_SETTINGS_MODULE='e2e_settings')
        # Escribe en certs/ de la carpeta actual
        os.chdir(folder)
        import generar_certs
        generar_certs.generar()

        import django
        from django.core.management import call_command
        django.setup()
        call_command('migrate', verbosity=0)
        create_data()
        call_command('runserver', f'127.0.0.1:{sys.argv[1]}', use_reloader=False)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == '__main__':
    main()
