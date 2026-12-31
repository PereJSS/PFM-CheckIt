"""Almacén S3/R2 en el que todos los hilos comparten la definición del servicio."""
import threading

import boto3
import botocore.session
from botocore.loaders import create_loader
from storages.backends.s3 import S3Storage

# boto3 abre una sesión por hilo, y cada una cargaba su copia de la definición de S3: 12 MB
_LOADER = create_loader()
# Sin él, los hilos que estrenan el almacén a la vez cargarían una copia cada uno
_connection_lock = threading.Lock()


class SharedModelS3Storage(S3Storage):
    """Se comparte la definición, no la conexión.

    botocore retoca la definición la primera vez que se usa cada operación: siempre igual, y con la
    firma s3v4 no afecta a los demás hilos. `connection` es de cada hilo; `bucket`, como en la
    librería, no.
    """

    def _create_session(self):
        core = botocore.session.get_session()
        core.register_component('data_loader', _LOADER)
        return boto3.Session(
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
            aws_session_token=self.security_token,
            botocore_session=core,
        )

    @property
    def connection(self):
        with _connection_lock:
            return super().connection
