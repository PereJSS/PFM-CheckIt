"""Comprobaciones de una imagen antes de decodificarla."""

# Un JPEG progresivo normal lleva unos 10 barridos
MAX_JPEG_SCANS = 100


def has_too_many_scans(data):
    """Si es un JPEG con barridos (SOS) repetidos para gastar CPU: decodificar 177 KB así
    preparados tarda 38 s. Dentro de los datos de un JPEG, esos dos bytes solo salen como marca."""
    return data[:2] == b'\xff\xd8' and data.count(b'\xff\xda') > MAX_JPEG_SCANS
