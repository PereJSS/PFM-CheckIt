# CheckIt

Plataforma web para inspecciones de propiedades con evidencias fotográficas, trazabilidad criptográfica y generación de informes periciales en PDF firmados digitalmente.

---

## Resumen funcional

CheckIt separa dos flujos de trabajo:

- Administrador: crea propiedades, gestiona operarios, asigna inspecciones (de entrada o de salida) y descarga informes. Mientras una inspección sigue abierta, puede cambiar su operario, su tipo y con cuál se compara.
- Operario: ejecuta la inspección en campo, sube evidencias y completa el proceso.

Cuando una inspección se completa, el backend puede generar un informe PDF firmado con certificado X.509 y con metadatos de integridad de evidencias (hash + TSA cuando se envía).

---

## Stack tecnológico

| Capa                | Tecnología                                   |
| ------------------- | -------------------------------------------- |
| Backend             | Django 5.2, Django REST Framework, SimpleJWT |
| Frontend            | React 19, Vite, Tailwind CSS v4              |
| Persistencia        | SQLite (local), PostgreSQL (producción)      |
| Firma PDF           | ReportLab, pyHanko                           |
| Integridad temporal | RFC3161 (TSA)                                |
| Tareas asíncronas   | Celery 5.6, Redis (broker)                   |

---

## Estructura del repositorio

```text
checkIt/
├── run_gunicorn.sh         # Arranque de Django con gunicorn
├── checkIt/
│   ├── Procfile             # Procesos web + worker para Render
│   ├── core/                # settings, urls, wsgi, asgi, celery.py
│   ├── users/               # auth y roles (admin/operario)
│   ├── propiedades/         # CRUD de propiedades
│   ├── inspecciones/        # inspecciones, evidencias, PDF, TSA, tasks.py
│   ├── integraciones/       # API Keys B2B y webhooks de PMS externos
│   ├── claims/              # Reclamaciones de daños: importes, facturas y plazos
│   ├── certs/               # clave/certificado de firma PDF
│   ├── media/               # ficheros subidos (excluido de git)
│   ├── tmp/                 # PDFs generados/firmados (excluido de git)
│   ├── generar_certs.py     # script para crear certificado local de firma
│   ├── seed_demo.py         # script de carga de datos demo
│   ├── manage.py
│   ├── requirements.in      # dependencias directas (se editan aquí)
│   └── requirements.txt     # lock generado con uv: todo fijado y con hashes (lo instalan Render y el CI)
├── frontend/
│   ├── src/
│   │   ├── pages/           # login, register, admin, inspeccion
│   │   ├── components/      # formularios y UI
│   │   ├── services/        # api, offline, authStorage
│   │   └── utils/
│   └── package.json
└── README.md
```

---

## Modelo de acceso y seguridad

### Roles

- Administrador
  - Gestiona propiedades.
  - Crea y elimina operarios.
  - Crea inspecciones.
  - Descarga informes PDF de inspecciones de sus propiedades.

- Operario
  - Ve únicamente sus inspecciones asignadas.
  - Sube evidencias de inspecciones asignadas.

### Reglas importantes de autorización

- El frontend protege rutas por rol:
  - / para administrador.
  - /operario para operario.
- El endpoint `claim-report` inicia la generación del PDF (async) o lo descarga si ya está listo; solo el admin propietario de la inspección puede acceder.
- El endpoint `claim-report-status` permite sondear el estado de generación (PENDIENTE / GENERANDO / LISTO / ERROR).
- El endpoint de subida de evidencias permite al operario asignado o al admin propietario.
- El endpoint `paquete-probatorio` solo lo puede usar el admin propietario.

### Sesión por pestaña

La sesión de frontend usa sessionStorage (no localStorage):

- Cada pestaña conserva su usuario de forma independiente.
- Un login en otra pestaña no sobrescribe la sesión activa al recargar.

---

## Puesta en marcha local

### Requisitos

- Python 3.10+ (`psycopg[binary]==3.3.4` no instala en versiones anteriores)
- Node.js 18+

### Backend

```bash
# Desde la raíz del repo
python3 -m venv .venv          # o, sin Python 3.10+ en el sistema: uv venv --python 3.11 .venv
source .venv/bin/activate
pip install -r checkIt/requirements.txt
# requirements.txt es un lock con hashes generado desde requirements.in.
# Para añadir o cambiar una dependencia: editar requirements.in y, desde checkIt/,
#   uv pip compile requirements.in --universal --python-version 3.10 --generate-hashes -o requirements.txt
# (conserva las versiones ya fijadas; --upgrade-package <paquete> para subir una)

cd checkIt
python manage.py migrate
python manage.py runserver
```

Backend disponible en:

- http://localhost:8000

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Frontend disponible en:

- http://localhost:5173

Tests (Vitest + Testing Library): `npm test`. Los vectores de `src/utils/__tests__/vectores_verificacion.json` salen del `merkle.py` real y `VectoresDelFrontendTest` los revalida en el backend.

Recorrido completo en un navegador (Playwright): `npm run test:e2e`. Crea una inspección, la hace un operario con el móvil, descarga el acta firmada y verifica la foto en `/verificar`. Arranca solo la app compilada, con la CSP de producción, y un Django con base de datos, fotos, certificados y sello de tiempo temporales: no usa `db.sqlite3` ni sale a la red. La primera vez hace falta el navegador: `npx playwright install chromium-headless-shell`. Usa el Python de `.venv`, u otro con `E2E_PYTHON`.

Vite proxifica automáticamente /api hacia http://localhost:8000 en desarrollo.

Nota: el script run_gunicorn.sh espera el entorno virtual en .env. Si prefieres .venv, ajusta ese script o crea el entorno con nombre .env.

## Certificado de firma (entorno local)

Para generar clave privada y certificado de firma X.509 de desarrollo:

```bash
cd checkIt
python generar_certs.py
```

Esto crea los archivos en checkIt/certs.

## Ejecución con gunicorn (producción)

Desde la raíz del repositorio y con el entorno virtual creado en .env:

```bash
chmod +x run_gunicorn.sh
./run_gunicorn.sh
```

Opcionalmente puedes indicar número de workers:

```bash
./run_gunicorn.sh 4
```

---

## Variables de entorno backend

El proyecto usa python-decouple. Variables disponibles:

| Variable              | Obligatoria | Descripción                                          |
| --------------------- | ----------- | ---------------------------------------------------- |
| `SECRET_KEY`          | Sí          | Clave secreta Django                                 |
| `DEBUG`               | No          | Por defecto `False`                                  |
| `ALLOWED_HOSTS`       | No          | Hosts permitidos                                     |
| `REDIS_URL`           | En producción | URL de Redis: broker de Celery y, si está definida, caché compartida (throttling y lock del re-sellado TSA) |
| `WEBHOOK_THROTTLE_RATE` | No        | Límite del endpoint de webhooks (por defecto `120/min`) |
| `INTEGRACIONES_THROTTLE_RATE` | No  | Límite de las vistas de gestión del panel de Integraciones (API keys, eventos, destinos, entregas) por usuario (por defecto `120/min`) |
| `AUDIT_THROTTLE_RATE` | No          | Límite de la auditoría pública por IP (por defecto `30/min`) |
| `VERIFICACION_THROTTLE_RATE` | No | Límite del verificador público por IP (por defecto `30/min`) |
| `PAQUETE_THROTTLE_RATE` | No        | Límite de descargas del paquete probatorio por usuario (por defecto `10/hour`) |
| `EVIDENCIAS_THROTTLE_RATE` | No     | Límite de subida de fotos por usuario (por defecto `60/min`); el móvil reintenta solo |
| `BRAND_THROTTLE_RATE` | No          | Límite de peticiones a la marca del cliente por usuario (por defecto `30/min`) |
| `CLAIMS_THROTTLE_RATE` | No         | Límite de peticiones a las reclamaciones por usuario (por defecto `120/min`) |
| `CLAIM_DOCUMENTS_THROTTLE_RATE` | No | Límite de subida de facturas por usuario (por defecto `30/min`) |
| `EVIDENCIAS_MAX_POR_INSPECCION` | No | Máximo de fotos por inspección (por defecto `300`); después, la subida responde `409` |
| `AUTH_LOGIN_THROTTLE_RATE` | No     | Límite de login por IP (por defecto `10/min`) |
| `AUTH_USUARIO_THROTTLE_RATE` | No   | Límite de login por username, independiente de la IP (por defecto `5/min`) |
| `AUTH_REFRESH_THROTTLE_RATE` | No   | Límite de refresco del token por IP (por defecto `30/min`) |
| `AUTH_LOGOUT_THROTTLE_RATE` | No    | Límite de cierre de sesión por IP (por defecto `30/min`) |
| `AUTH_REGISTER_THROTTLE_RATE` | No  | Límite de registro por IP (por defecto `5/min`) |
| `AUTH_INVITACION_THROTTLE_RATE` | No | Límite de comprobación de invitaciones por IP (por defecto `10/min`) |
| `FRONTEND_URL` | No | Base de los enlaces de invitación (por defecto `https://pfm-check-it.vercel.app`) |
| `NUM_PROXIES`         | No          | Proxies de confianza delante de la app, para obtener la IP real de `X-Forwarded-For` (por defecto `1`). **En Render es `2`** (Cloudflare + balanceador de Render; verificado el 15 oct de 2026). Con un valor bajo, la identidad del throttling es la IP del proxy y los clientes comparten contador; con uno alto, se elude falsificando `X-Forwarded-For` |
| `WEBHOOK_SALIENTE_TIMEOUT_CONEXION` | No | Timeout de conexión de los webhooks salientes en segundos (por defecto `3`) |
| `WEBHOOK_SALIENTE_TIMEOUT` | No     | Timeout de lectura de los webhooks salientes en segundos (por defecto `5`) |
| `WEBHOOK_SALIENTE_MAX_REINTENTOS` | No | Reintentos ante 5xx o error de red (por defecto `5`) |
| `WEBHOOK_SALIENTE_BACKOFF_BASE` | No | Base del backoff exponencial en segundos: `base·2^n` (por defecto `30`) |
| `WEBHOOK_SALIENTE_MAX_DESTINOS` | No | Máximo de destinos activos por administrador (por defecto `10`) |
| `WEBHOOK_SALIENTE_PERMITIR_LOCAL` | No | **Solo desarrollo.** Permite `http` y destinos locales o privados, desactivando la protección SSRF (por defecto `False`). Con `DEBUG=False` el arranque avisa (`integraciones.W001`) |
| `WEBHOOK_ENTREGAS_RETENCION_DIAS` | No | Días que se conservan las entregas cerradas (entregadas o fallidas) antes de la purga vía Celery beat, cada hora (por defecto `90`) |
| `WEBHOOK_EVENTOS_RETENCION_DIAS` | No | Días que se conservan los eventos recibidos del PMS que quedaron en `ERROR` o `IGNORADO` antes de la purga vía Celery beat, cada hora (por defecto `90`) |
| `WEBHOOK_SALIENTE_GRACIA_SEG` | No | Segundos que el barrido del outbox deja a un evento recién registrado antes de despacharlo él (el despacho normal es al confirmar la transacción; por defecto `120`) |
| `WEBHOOK_SALIENTE_VENTANA_HORAS` | No | Horas tras las que un evento del outbox que no se pudo despachar se descarta con un error en el log (por defecto `48`). Si el servicio está parado más tiempo, esos eventos no se envían |
| `WEBHOOK_SALIENTE_MAX_INTENTOS_DESPACHO` | No | Intentos de despacho de un evento del outbox antes de descartarlo (por defecto `5`). Un fallo con la base de datos caída no gasta intentos |
| `BACKEND_PUBLIC_URL` | No | URL pública del backend, base de los enlaces absolutos de los webhooks como `pdf_url` (por defecto `https://pfm-checkit.onrender.com`) |
| `PDF_URL_CADUCIDAD_HORAS` | No | Validez en horas del enlace firmado de descarga del PDF que lleva el webhook `pdf.listo` (por defecto `72`) |
| `PDF_GENERANDO_CADUCA_MIN` | No | Minutos tras los que un PDF que sigue en `GENERANDO` se da por perdido (worker muerto) y `claim-report` lo vuelve a encolar (por defecto `15`) |
| `AWS_STORAGE_BUCKET_NAME` | En producción | Bucket S3 compatible (Cloudflare R2) para las fotos y los PDF. **Si está definida, se activa el almacenamiento en el bucket**; si no, se usa el disco local `media/`, que en Render se borra en cada deploy |
| `AWS_ACCESS_KEY_ID` | Con bucket | Clave de acceso del token de API del bucket (en R2: *Manage R2 API Tokens*, permiso *Object Read & Write* sobre ese bucket) |
| `AWS_SECRET_ACCESS_KEY` | Con bucket | Secreto de ese token |
| `AWS_S3_ENDPOINT_URL` | Con R2 | Endpoint S3 de la cuenta: `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` (sin el nombre del bucket). Vacío en AWS S3 |
| `AWS_S3_REGION_NAME` | No | Región del bucket (por defecto `auto`, la que usa R2) |
| `AWS_QUERYSTRING_EXPIRE` | No | Segundos de validez de las URL firmadas de las fotos (por defecto `3600`). El bucket es privado: nunca se sirve una foto sin firma |
| `TSA_URL`             | No          | Servidor de sellado RFC 3161 de cada foto (por defecto FreeTSA)   |
| `TSA_TIMEOUT`         | No          | Timeout en segundos del sellado TSA, aplicado a la conexión y a cada lectura (por defecto `3`; valores no válidos o ≤ 0 vuelven a `3`). Si se supera, la evidencia se guarda sin sello |
| `TSA_USUARIO` / `TSA_PASSWORD` | No | Basic auth de la TSA, si la exige |
| `TSA_CERT_CLIENTE` / `TSA_CLAVE_CLIENTE` | No | Rutas del certificado y la clave de cliente para mTLS (o un único PEM con los dos en `TSA_CERT_CLIENTE`) |
| `TSA_CERT` | Recomendada | Ruta del certificado de la TSA (PEM o DER). Los tokens se verifican contra él (firma, EKU timeStamping y validez en la hora del sello); sin él solo se comprueba su integridad con el certificado que trae el propio token, y el sello nunca cuenta como verificado ni cualificado. Una `TSA_URL` en `http` solo se admite con este certificado fijado |
| `TSA_POLITICA` | No | OID de política de sellado, si la TSA lo pide |
| `TSA_CUALIFICADA` | No | `True` solo si la TSA es un prestador cualificado eIDAS; se refleja en el PDF (por defecto `False`) |
| `TSA_MANIFIESTO_URL` | No | TSA (idealmente cualificada) para la raíz Merkle de cada inspección y para el sello de la firma del PDF. Vacía: se usa la TSA de las fotos con toda su configuración |
| `TSA_MANIFIESTO_TIMEOUT`, `_USUARIO`, `_PASSWORD`, `_CERT_CLIENTE`, `_CLAVE_CLIENTE`, `_CERT`, `_POLITICA`, `_CUALIFICADA` | No | Igual que las `TSA_*` anteriores, para esa TSA (timeout por defecto `10`) |
| `SENTRY_DSN` | No | DSN del proyecto de Sentry del backend. Vacía: sin Sentry (ver «Errores en Sentry») |
| `SENTRY_ENVIRONMENT` / `SENTRY_TRACES_SAMPLE_RATE` | No | Entorno de los eventos (por defecto `production`) y fracción de peticiones con traza (por defecto `0.1`) |
| `PDF_SIGNING_PKCS12_PATH` / `PDF_SIGNING_PKCS12_PASSWORD` | No | Sello de empresa en PKCS#12 (`.p12`/`.pfx`). Si se define, sustituye a `PDF_SIGNING_KEY_PATH` + `PDF_SIGNING_CERT_PATH` |
| `PDF_FIRMA_SELLO_TIEMPO` | No | Añade a la firma del PDF un sello de la TSA del manifiesto (PAdES-B-T; por defecto `true`). Si la TSA no responde, se firma sin sello y se avisa en el log |
| `TSA_RESELLO_BATCH_SIZE` | No        | Máximo de evidencias sin sello que reintenta cada ejecución de la tarea periódica (por defecto `20`) |
| `TSA_RESELLO_MAX_FALLOS` | No        | Fallos consecutivos tras los que se corta el lote (por defecto `3`) |
| `TSA_RESELLO_PAUSA_SEG` | No        | Pausa en segundos entre peticiones a la TSA durante el re-sellado (por defecto `1`) |
| `TSA_RESELLO_INTERVALO_MIN` | No     | Minutos entre ejecuciones del re-sellado vía Celery beat (por defecto `10`) |
| `DB_HOST`             | Producción  | Host PostgreSQL                                      |
| `DB_NAME`             | Producción  | Nombre de la base de datos                           |
| `DB_USER`             | Producción  | Usuario PostgreSQL                                   |
| `DB_PASSWORD`         | Producción  | Contraseña PostgreSQL                                |
| `DB_PORT`             | No          | Puerto PostgreSQL (por defecto `5432`)               |
| `CORS_ALLOWED_ORIGINS`| No          | Orígenes permitidos para CORS                        |
| `CSRF_TRUSTED_ORIGINS`| No          | Orígenes de confianza para CSRF                      |
| `SECURE_HSTS_SECONDS` | No          | HSTS de la API en segundos (por defecto 1 año fuera de `DEBUG`; `0` lo retira). Fuera de `DEBUG` se confía en `X-Forwarded-Proto` del proxy de Render |

Ejemplo mínimo de .env para desarrollo local (sin Redis):

```env
SECRET_KEY=tu_clave_local_segura
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
```

Sin `REDIS_URL`, el broker apunta a `redis://localhost:6379/0`. La API funciona con normalidad pero el endpoint `claim-report` requiere Redis y un worker Celery corriendo para generar el PDF.

---

## Alta de clientes (invitaciones)

El registro público está cerrado: cada administrador (cliente) se da de alta con un enlace de un solo uso que crea el superusuario desde la Shell de Render (o en local):

```bash
python manage.py crear_invitacion [--email cliente@empresa.com] [--dias 7]
```

Imprime el enlace una sola vez (`…/register#invitacion=<token>`); en la BD solo queda la huella sha256 del token. Con `--email`, solo vale para ese email. Caduca a los 7 días (1–30). Las invitaciones se ven en `/admin/` en solo lectura; borrar una la revoca. El enlace es una credencial: mándalo por un canal privado, no lo pegues en chats o tickets con registro.

## Baja y supresión de operarios

Dar de baja a un operario desde el panel solo desactiva su cuenta. Para borrar después sus datos personales (p. ej. si pide la supresión), desde la Shell de Render:

```bash
python manage.py pseudonymize_operator <id>            # enseña qué haría
python manage.py pseudonymize_operator <id> --confirm  # lo hace; no se puede deshacer
```

Borra nombre, correo y contraseña, y cambia el usuario por `operario-<id>`, también en el historial de `/admin/`. Sus inspecciones se conservan y siguen siendo verificables: el manifiesto sellado no lleva datos del operario. **No cambia** los PDF ya emitidos, los paquetes descargados, las copias de seguridad ni lo que alguien haya escrito en notas o descripciones.

## Datos de demo

Desde checkIt/ con entorno virtual activo:

```bash
python manage.py shell < seed_demo.py
```

La contraseña de las cuentas se toma de `DEMO_PASSWORD`; sin ella se genera una al azar y se enseña al final.

El seed crea dos administradores con un operario cada uno, 6 propiedades y 6 inspecciones de ejemplo repartidas entre ambos administradores. Es solo para desarrollo local: no lo ejecutes en producción.

---

## API principal

Base URL: /api/v1

### Autenticación

| Método | Ruta            | Descripción                  | Auth    |
| ------ | --------------- | ---------------------------- | ------- |
| POST   | /auth/invitacion/ | Comprueba una invitación sin gastarla (`{"invitacion": …}` → `{"email": …}`, vacío si no es nominativa). POST para que el token no quede en el log | Pública |
| POST   | /auth/register/ | Alta de administrador **solo con invitación** (campo `invitacion`). La invitación vale una vez; falsa, caducada o usada dan el mismo `400`. Si es nominativa, el email tiene que coincidir | Pública |
| POST   | /auth/login/    | Obtiene access y refresh JWT | Pública |
| POST   | /auth/refresh/  | Renueva access **y refresh**: el refresh enviado queda anulado (rotación); guarda siempre el nuevo. Si vuelve un refresh ya rotado cuyo sucesor también se rotó (dos clientes con la misma cadena: posible robo), se anulan todos los refresh del usuario; una respuesta perdida o un refresh cerrado con logout solo dan 401 | Pública |
| POST   | /auth/logout/   | Anula el refresh enviado (`{"refresh": …}`); el access vale hasta que caduca | Pública |
| GET    | /auth/me/       | Usuario autenticado actual   | JWT     |

### Operarios

| Método | Ruta                      | Descripción      | Auth        |
| ------ | ------------------------- | ---------------- | ----------- |
| GET    | /usuarios/operarios/      | Lista operarios  | JWT (admin) |
| POST   | /usuarios/operarios/      | Crea operario    | JWT (admin) |
| DELETE | /usuarios/operarios/{id}/ | Elimina operario | JWT (admin) |
| GET    | /brand/                   | Nombre y logotipo del cliente en sus actas | JWT (admin) |
| PATCH  | /brand/                   | Cambia el nombre (`display_name`; vacío, lo quita) | JWT (admin) |
| PUT    | /brand/logo/              | Sube el logotipo (`logo`: PNG o JPG, hasta 2 MB) | JWT (admin) |
| DELETE | /brand/logo/              | Quita el logotipo | JWT (admin) |

### Propiedades

| Método    | Ruta               | Descripción                 | Auth        |
| --------- | ------------------ | --------------------------- | ----------- |
| GET       | /propiedades/      | Lista propiedades del admin | JWT         |
| POST      | /propiedades/      | Crea propiedad              | JWT         |
| GET       | /propiedades/{id}/ | Detalle propiedad           | JWT (owner) |
| PUT/PATCH | /propiedades/{id}/ | Actualiza propiedad         | JWT (owner) |
| DELETE    | /propiedades/{id}/ | Elimina propiedad           | JWT (owner) |

Cada propiedad admite un `external_id` opcional (único por admin): el identificador de esa propiedad en el PMS del cliente, usado para enlazar los webhooks entrantes.

Cada propiedad admite también `plantilla_checklist` (una plantilla del mismo admin, o `null`) y devuelve `plantilla_efectiva`: la que usarán sus inspecciones nuevas (`origen`: `propiedad` o `defecto`).

### Checklists (#19)

| Método    | Ruta                                  | Descripción                                                     | Auth        |
| --------- | ------------------------------------- | --------------------------------------------------------------- | ----------- |
| GET/POST  | /plantillas-checklist/                | Lista o crea plantillas (solo JSON)                             | JWT (admin) |
| GET/PUT/PATCH/DELETE | /plantillas-checklist/{id}/ | Detalle, edición (exige `version`; 409 si cambió) o borrado     | JWT (owner) |
| POST      | /plantillas-checklist/{id}/duplicar/  | Copia con nombre «… (copia)»                                    | JWT (owner) |
| GET       | /inspecciones/{id}/checklist/         | Estancias y puntos, o `{"tiene_checklist": false}`              | JWT con alcance por rol |
| POST      | /inspecciones/{id}/checklist/         | Aplica una plantilla a una inspección abierta (`reemplazar` solo sin marcas ni fotos) | JWT (admin propietario) |
| PATCH     | /inspecciones/{id}/checklist/puntos/{punto}/ | Marca `OK`, `DANO`, `NO_APLICA` o `null`, con `nota` y `marcado_en_dispositivo` | JWT (operario asignado o admin propietario) |

Una plantilla es `{"estancias": [{"nombre", "puntos": [{"texto", "requiere_foto"}]}]}` (1–40 estancias, 1–40 puntos por estancia, 400 en total). Al crear una inspección (admin o checkout del PMS) se copia la plantilla de la propiedad o la por defecto del cliente; editar o borrar la plantilla después no cambia esa copia. Sin plantilla, la inspección funciona como antes. Con checklist, completar da `409` con `faltas` mientras haya puntos sin marcar, daños sin foto o puntos con `requiere_foto` sin foto. Una foto se enlaza a un punto con el campo `punto` de la subida; si el punto no es de la inspección, la foto se guarda sin enlazar y la respuesta trae `aviso`. El checklist lo declara el operario: sale en el acta firmada y en `expediente.json`, y desde el manifiesto v2 se sella en su última hoja al completar (`"sellado": true`); en los manifiestos v1 quedó fuera del sello (`"sellado": false`). Al reabrir una inspección con el manifiesto sellado, su estado se archiva en `manifiestos_anteriores` (sin sello, no hay registro que archivar). El acta y el paquete leen el checklist vigente al generarse: mientras la inspección está completada no se puede cambiar.

### Inspecciones y evidencias

| Método    | Ruta                             | Descripción                          | Auth                                        |
| --------- | -------------------------------- | ------------------------------------ | ------------------------------------------- |
| GET       | /inspecciones/                   | Lista inspecciones filtradas por rol | JWT                                         |
| POST      | /inspecciones/                   | Crea inspección. Con la cabecera opcional `Idempotency-Key` (1-64 caracteres ASCII sin espacios, única por cliente), repetir la petición devuelve `200` con la ya creada; con otros datos, `409` | JWT                                         |
| GET       | /inspecciones/{id}/              | Detalle inspección                   | JWT con alcance por rol                     |
| PUT/PATCH | /inspecciones/{id}/              | Actualiza inspección                 | JWT con alcance por rol                     |
| DELETE    | /inspecciones/{id}/              | Elimina inspección                   | JWT con alcance por rol                     |
| GET       | /inspecciones/{id}/claim-report/        | Inicia generación de PDF (202) o descarga si ya está listo (200) | JWT (admin propietario) |
| GET       | /inspecciones/{id}/claim-report-status/ | Estado del PDF: PENDIENTE / GENERANDO / LISTO / ERROR            | JWT (admin propietario) |
| GET       | /inspecciones/{id}/paquete-probatorio/  | ZIP del expediente verificable sin CheckIt (409 si falta algo; 503 si el almacén no responde)   | JWT (admin propietario) |
| POST      | /inspecciones/{id}/evidencias/          | Sube evidencia; el servidor calcula su SHA-256 y rechaza un `hash_sha256` que no coincida. Repetir el mismo envío (misma foto y mismos datos) devuelve `200` con la evidencia ya guardada, sin duplicarla. Si el almacén de archivos no responde, `503` y no se guarda nada | JWT (operario asignado o admin propietario) |

**Entrada y salida (ADR-008).** Los dos campos son opcionales:

- `kind`: `CHECK_IN`, `CHECK_OUT` o `null` (sin especificar).
- `baseline`: en una salida, el id de la inspección con la que se compara. Tiene que ser anterior, estar completada y ser de la misma propiedad, sea del tipo que sea. Al crear una salida sin mandar `baseline` se elige la última completada; con `null`, ninguna. Una inspección de otro cliente responde lo mismo que una que no existe (`400`).

Con la inspección completada, `kind`, `baseline` y `propiedad` no se pueden cambiar (`409`), y una inspección que es referencia de otra no puede cambiar de propiedad. `compared_by_count` dice cuántas se comparan con ella: al borrarla, esas se quedan sin `baseline`, pero su manifiesto conserva el número y la raíz.

### Reclamaciones de daños

El administrador prepara la reclamación de los daños de una salida completada (ADR-009). Es una valoración suya, posterior al sello: no cambia el manifiesto, el acta ni el paquete. Todas las rutas son del admin propietario: un operario recibe `403` y otro cliente, `404`.

| Método | Ruta | Descripción |
| ------ | ---- | ----------- |
| GET    | /claims/ | Lista con el total y sin los daños; filtro `?inspeccion=` |
| POST   | /claims/ | Abre un borrador: `inspeccion` y, si se sabe, `guest_checkout_date`. `409` si no es una salida completada con daños sellados o ya hay un borrador |
| GET/PATCH/DELETE | /claims/{id}/ | Detalle con total y plazos, cambio del día de salida o borrado con sus documentos |
| GET    | /claims/{id}/damages/ | Daños sellados que se pueden reclamar |
| POST   | /claims/{id}/items/ | Añade un daño: `point_id`, `kind` (`BREAKAGE`, `STAIN`, `MISSING`, `OTHER`), `cause`, `object_name`, `purchase_date`, `cost_basis` (`REPAIR`, `REPLACEMENT`) y `cost` en euros |
| PATCH/DELETE | /claims/{id}/items/{item}/ | Cambia o quita un daño |
| POST   | /claims/{id}/items/{item}/documents/ | Adjunta `file` (PDF, JPG o PNG; 10 MB; 5 por daño) con `kind` (`INVOICE`, `ESTIMATE`). `503` si el almacén no responde |
| GET/DELETE | /claims/{id}/documents/{doc}/ | Descarga el original, siempre como adjunto, o lo borra |
| POST   | /claims/{id}/issue/ | Emite: exige el sello de tiempo, el día de salida y la causa y el coste de cada daño |
| POST   | /claims/{id}/correct/ | Copia una emitida en un borrador con la versión siguiente |

- **Una emitida no se edita.** Sí se puede borrar entera, y borrar sus facturas porque pueden llevar datos personales: la factura desaparece de todas las versiones y en las emitidas queda solo su huella SHA-256. El archivo se borra del almacén en segundo plano y, si no responde, se reintenta cada 5 minutos.
- **Versiones:** el número de una borrada no se reutiliza. Hasta 20 reclamaciones por inspección.
- **Si la inspección se reabre**, `root_is_current` pasa a `false` y la reclamación ya no se puede emitir ni corregir.
- **Borrar una inspección con reclamaciones** (o su propiedad) responde `409`: antes hay que borrar las reclamaciones.
- **Plazos:** los de Airbnb, contados desde la salida del huésped. Están en `claims/deadlines.py` con su fuente y la fecha en que se consultaron.

### Auditoría pública

| Método | Ruta               | Descripción                            | Auth    |
| ------ | ------------------ | -------------------------------------- | ------- |
| GET    | /audit/{id}/       | Consulta hash y timestamp de evidencia | Pública |
| GET    | /audit/{id}/token/ | Descarga token TSA en binario          | Pública |

### Verificador público

| Método | Ruta           | Descripción                              | Auth    |
| ------ | -------------- | ---------------------------------------- | ------- |
| POST   | /verificacion/ | Prueba de inclusión y sellos de una foto | Pública |

Cuerpo JSON: `{"clave": "<64 hex>", "sha256": "<64 hex>"}`.

Hacen falta la foto (`sha256`) y la clave de verificación de la inspección, que llega con el acta: PDF, webhook (`clave_verificacion`) y paquete probatorio. La clave es aleatoria y no se deduce de las fotos. Sin ella la respuesta es un 404, exista o no la foto, y ni se consulta: tener una foto no enseña nada. Quien tenga el acta y la foto sí ve las fechas de sus sellos y cuántas fotos y reaperturas tiene esa inspección. La clave y el hash van en el cuerpo y no en la URL, para que no queden en los logs de acceso ni en los proxies. No se puede rotar: quien la recibe conserva la consulta. Los PDF generados antes de añadir la clave no la llevan hasta que se regeneren.

Solo devuelve datos criptográficos, sin ids ni datos del cliente, y no da un veredicto: lo comprueba quien consulta recalculando la raíz con `prueba` y validando el sello (`token`, RFC 3161, en base64) con `openssl ts -verify`. `manifiestos` va del más antiguo al vigente, porque el primer sello es el que prueba la anterioridad; `vigente: false` indica un manifiesto archivado al reabrir, y las raíces sin sellar no se archivan. `anomalias` cuenta los datos guardados que no se pudieron leer o no cuadran: con 0, una lista vacía significa que la foto aún no ha entrado en ningún manifiesto. `truncado` es `true` con más de 20 manifiestos archivados o 20.000 hojas por petición. Cada manifiesto lleva su `version`. En v1 la hoja es el hash de la foto y `metadatos_sha256` es `null`; desde v2 la hoja es `0x01 ‖ sha256(foto) ‖ metadatos_sha256`, el hash de los metadatos declarados con su sal, así que se puede rehacer sin recibir ni la estancia ni la descripción. Responde 400 si la clave o la foto no tienen 64 caracteres hexadecimales, y 404 si la clave no existe o la foto no es de esa inspección.

La página pública `/verificar` del frontend usa este endpoint para quien no tiene cuenta: el navegador calcula el hash de la foto, que no se sube, y solo envía el hash y la clave. Después recalcula la inclusión en cada manifiesto y la huella y la hora de cada sello. La firma del sello no se valida en el navegador: la página da el `.tst` y el comando de `openssl`. Hace falta el archivo exacto; una copia recomprimida tiene otro hash.

### Integraciones (PMS externos)

| Método | Ruta                             | Descripción                                             | Auth            |
| ------ | -------------------------------- | ------------------------------------------------------- | --------------- |
| GET    | /integraciones/api-keys/         | Lista las API Keys del admin (sin la clave)             | JWT (admin)     |
| POST   | /integraciones/api-keys/         | Crea API Key `{"nombre": "..."}`; la clave solo se muestra en esta respuesta | JWT (admin) |
| DELETE | /integraciones/api-keys/{id}/    | Revoca la API Key (404 si es de otro admin)             | JWT (admin)     |
| GET    | /integraciones/eventos/          | Últimos 50 eventos recibidos y su estado                | JWT (admin)     |
| POST   | /webhooks/pms/                   | Recibe un evento del PMS                                | API Key         |
| GET/POST | /integraciones/destinos/       | Lista o crea destinos de webhooks salientes; el secreto solo se muestra al crear | JWT (admin) |
| GET/PATCH/DELETE | /integraciones/destinos/{id}/ | Detalle, edición (`activo`, `eventos`…) o borrado del destino | JWT (admin) |
| POST   | /integraciones/destinos/{id}/rotar-secreto/ | Genera un secreto nuevo (el anterior deja de valer) y lo muestra una vez | JWT (admin) |
| GET    | /integraciones/entregas/         | Últimas 50 entregas; filtros `?destino=` y `?estado=`   | JWT (admin)     |
| POST   | /integraciones/entregas/{id}/reintentar/ | Reencola una entrega `FALLIDA` o `PENDIENTE` atascada (>10 min); 409 en otro caso | JWT (admin) |

---

## Webhooks de PMS (API Keys)

CheckIt puede recibir eventos de un PMS/ERP externo (Guesty, Hostaway, Smoobu…) sin que el cliente cambie de software. Flujo: **reserva finalizada → inspección pendiente automática**.

1. El admin crea una API Key en `POST /api/v1/integraciones/api-keys/` y la configura en su PMS. Solo se guarda su hash SHA-256: si se pierde, se revoca y se crea otra.
2. El admin rellena el `external_id` de cada propiedad con el ID que usa su PMS.
3. El PMS envía los eventos:

```http
POST /api/v1/webhooks/pms/
Authorization: Api-Key ck_<prefijo>_<secreto>
Content-Type: application/json

{
  "event_id": "evt_123",
  "event_type": "reservation.checkout",
  "provider": "guesty",
  "data": { "property_id": "LISTING-42", "reservation_id": "R-998" }
}
```

| Respuesta | Significado |
| --------- | ----------- |
| `202`     | Evento nuevo guardado y encolado en Celery |
| `202` con `"duplicado": true` | Reenvío de un evento que quedó en `RECIBIDO` o `ERROR`: se vuelve a encolar (p. ej. tras enlazar el `external_id` que faltaba) |
| `200` con `"duplicado": true` | Reenvío de un evento ya `PROCESADO` o `IGNORADO`; no se repite |
| `400`     | Payload inválido (falta `event_id` o `event_type`, o `data.property_id` no es texto/número, o pasa de 100 caracteres, en un checkout) |
| `401`     | API Key ausente, incorrecta o revocada |
| `429`     | Límite de peticiones superado (`WEBHOOK_THROTTLE_RATE`, por defecto `120/min`) |

Seguridad:

- La API Key **solo** sirve en `/webhooks/pms/`; no da acceso al resto de la API (que sigue siendo JWT). Una clave filtrada no permite leer evidencias ni gestionar operarios.
- El evento solo puede crear inspecciones en propiedades del admin dueño de la clave.
- Idempotencia por `(admin, provider, event_id)` + bloqueo de fila al procesar: los reintentos nunca duplican inspecciones.
- **Recuperación**: Celery beat ejecuta cada 5 min `requeue_stuck_pms_events`, que vuelve a encolar los eventos que llevan más de 10 min en `RECIBIDO` porque su tarea se perdió (worker muerto, Redis vaciado).
- `data.property_id` se normaliza (texto, sin espacios) igual que el `external_id` de la propiedad.
- **Datos mínimos (RGPD):** de `data` solo se guarda `property_id`, y solo en `reservation.checkout`; lo demás que mande el PMS (p. ej. datos del huésped) se descarta al recibirlo. `event_id`, `provider`, `event_type` y `property_id` se guardan tal cual: no deben llevar datos personales.
- Los eventos en `ERROR` o `IGNORADO` se borran a los `WEBHOOK_EVENTOS_RETENCION_DIAS` días del último intento. Los `PROCESADO` se conservan, porque evitan que un reenvío duplique la inspección.

Procesamiento (`integraciones/tasks.py`): `reservation.checkout` crea una inspección de salida (`CHECK_OUT`) `PENDIENTE` y sin operario, que el admin asigna desde el panel. Se compara con la última inspección completada de la propiedad, si la hay. Si la propiedad no existe el evento queda en `ERROR` (visible en `/integraciones/eventos/`); otros tipos de evento quedan en `IGNORADO`. Si el broker Redis no responde (timeout de 2 s), el evento se procesa en línea para no perderlo. Si el procesamiento falla en línea o tras los 3 reintentos de Celery, el evento queda en `ERROR` con el motivo, y el PMS puede reenviarlo.

---

## Webhooks salientes (CheckIt → PMS)

Cada admin puede registrar destinos (`/integraciones/destinos/`, o desde la pestaña **Integraciones** del panel) para que CheckIt avise a su PMS:

- `inspeccion.completada`: la inspección pasa a `COMPLETADA`.
- `pdf.listo`: el PDF firmado pasa a `LISTO`. Lleva `pdf_url` (enlace firmado con caducidad, `pdf_url_caduca`) y `pdf_manifiesto_raiz`, la raíz que describe ese PDF.
- `manifiesto.sellado`: la TSA sella la raíz del manifiesto Merkle (al completar, o más tarde en el re-sellado periódico si la TSA estaba caída).
- `inspeccion.reabierta`: una inspección completada se reabre y su raíz deja de ser la vigente. Lleva el bloque `reapertura` con `raiz` (la que deja de valer), `sellada` y `tsa_timestamp`; no lleva `manifiesto`, porque al reabrir no hay ninguno vigente. Se emite también si la raíz no llegó a sellarse, porque pudo salir ya en `inspeccion.completada`.

Los eventos se emiten solo en la transición (señales sobre `Inspeccion`, y señales propias `pdf_listo`, `manifiesto_sellado` y `manifiesto_reabierto` para lo que se guarda con UPDATE). Los destinos nuevos se suscriben a todos los eventos; los ya creados conservan su lista (la migración `integraciones` 0005 añadió `inspeccion.reabierta` a los que reciben la raíz).

**Outbox.** Cada evento se guarda en la tabla `EventoSaliente` dentro de la misma transacción que el cambio que lo origina, y se reparte (una entrega por destino) al confirmarse. Si el proceso muere entre medias, el evento sigue `PENDIENTE` y lo despacha el barrido periódico (`despachar_eventos_salientes`, cada 5 min) pasados `WEBHOOK_SALIENTE_GRACIA_SEG`. Un evento que no se puede despachar en `WEBHOOK_SALIENTE_VENTANA_HORAS`, o tras `WEBHOOK_SALIENTE_MAX_INTENTOS_DESPACHO` intentos, se descarta con un error en el log. Un destino creado después del evento no lo recibe.

Payload:

```json
{"event_id": "…", "tipo": "manifiesto.sellado", "fecha": "…", "ocurrido": "…", "secuencia": 42,
 "data": {"inspeccion_id": 7, "propiedad_id": 2, "external_id": "LISTING-42", "estado": "COMPLETADA", "pdf_estado": "PENDIENTE",
          "kind": "CHECK_OUT", "baseline": {"inspeccion_id": 1, "raiz": "3b1c…"},
          "manifiesto": {"raiz": "9f86…", "version": 3, "hojas": 13, "evidencias": 12, "tsa_token": "MIIE…", "tsa_timestamp": "2026-10-22T09:15:03+00:00",
                         "tsa_url": "https://freetsa.org/tsr", "tsa_cualificada": false, "tsa_verificado": true,
                         "raiz_anterior": null}}}
```

`version` es la del manifiesto (1, 2 o 3) y `evidencias`, el número de fotos selladas. Desde v2, `hojas` cuenta además la hoja del checklist, si lo hay, y en v3 la de la inspección. Si el manifiesto guardado no se puede leer, ambos van a `null`. El webhook no lleva los metadatos sellados ni las sales: para eso está el paquete probatorio.

**Entrada y salida.** `kind` es `CHECK_IN`, `CHECK_OUT` o `null` (sin especificar). En una salida, `baseline` es la inspección con la que se compara (`inspeccion_id` y `raiz`), o `null` si no hay ninguna. Con la inspección completada son los datos sellados, aunque la referencia se borre después. `raiz` va a `null` si la inspección no está completada o si la referencia no tenía entonces una raíz con sello de tiempo.

**Checklist.** Si la inspección tiene checklist, `data` lleva el bloque `checklist`: `plantilla`, `plantilla_version`, los recuentos (`puntos`, `ok`, `danos`, `no_aplica`, `sin_marcar`) y `lista_danos` (`punto_id`, `estancia`, `punto`, `evidencias`). No lleva las notas del operario, que son texto libre y pueden contener datos personales.

**Testigo externo de la raíz.** El bloque `manifiesto` va en todos los eventos desde que la inspección se completa (`tsa_*` en `null` hasta que se sella). Así el PMS guarda una copia de la raíz fuera del control de CheckIt. Para que sirva de testigo, el receptor debe:

- **Conservar la primera raíz** de cada `inspeccion_id` y alertar si después llega otra distinta. Una reapertura legítima también cambia la raíz: llega antes un `inspeccion.reabierta` con la raíz que deja de valer, y la nueva trae en `raiz_anterior` la última raíz **sellada** archivada (las no selladas no se archivan, así que no es necesariamente la inmediatamente anterior). Una raíz que cambia sin ese aviso obliga a CheckIt a explicarla (las anteriores quedan en `manifiestos_anteriores` y en el paquete probatorio).
- **Verificar el sello por su cuenta** con `tsa_token` (token RFC 3161 en base64) y el certificado de la TSA: `openssl ts -verify -digest <raiz> -token_in -in token.tst -CAfile tsa.pem -partial_chain` (`-partial_chain` porque el certificado de la TSA no suele ser autofirmado; con su raíz: `-CAfile raiz.pem -untrusted tsa.pem`). `tsa_timestamp`, `tsa_cualificada` y `tsa_verificado` son lo que declara CheckIt, solo informativos.
- **Detectar huecos con `secuencia`**: cada destino numera sus entregas 1, 2, 3… Si después de la 41 llega la 43, la 42 no llegó (p. ej. quedó `FALLIDA`) y se puede reintentar desde el panel. Los reintentos de una entrega conservan su número, así que un número repetido es un duplicado. Un destino desactivado no recibe ni numera eventos mientras lo está. Las entregas se purgan pasado un tiempo.

Cabeceras: `X-CheckIt-Signature: sha256=<hex>` (HMAC-SHA256 del cuerpo crudo con el secreto `whsec_…`), `X-CheckIt-Event` y `X-CheckIt-Delivery` (estable entre reintentos). El receptor debe verificar la firma con comparación en tiempo constante, rechazar `fecha` antiguas y **deduplicar por `X-CheckIt-Delivery`**: la entrega es *at-least-once*. `fecha` es la hora en que el evento se reparte a los destinos (los reintentos reenvían el mismo cuerpo firmado, con la misma `fecha`); `ocurrido`, la del cambio que lo originó, que es la que sirve para ordenar. Si el receptor rechaza `fecha` antiguas, que la ventana cubra los reintentos (backoff de hasta ~16 min) o los reintentos manuales que quiera aceptar.

- **Reintentos**: ante 5xx o error de red, backoff exponencial (`30·2^n` s, hasta 5). Un 4xx o 3xx deja la entrega `FALLIDA` sin reintentar; no se siguen redirecciones.
- **Recuperación**: Celery beat ejecuta cada 5 min `reencolar_entregas_atascadas` (entregas `PENDIENTE` sin actividad >10 min, p. ej. con el broker caído) y `despachar_eventos_salientes` (eventos del outbox sin repartir). También se pueden reintentar a mano.
- **Protección SSRF**: solo `https`; se rechazan userinfo, `\`, URLs ambiguas y hosts que resuelvan a IPs privadas, loopback, link-local, metadatos de nube o rangos de transición IPv6. La IP se valida en el momento de conectar y la conexión se fija a esa IP (con SNI y certificado del hostname original), sin proxies del entorno. Depende de `requests==2.32.4` y `urllib3==2.2.3`: revisar `integraciones/salientes.py` antes de actualizarlas.
---

## Documentación de la API (OpenAPI) y límites de peticiones

La documentación es pública porque la usan los integradores de PMS:

- Esquema: `/api/v1/schema/`
- Swagger: `/api/v1/docs/`. Para probar el webhook, pulsa **Authorize** en `ApiKeyAuth` y escribe `Api-Key ck_<prefijo>_<secreto>`.
- Redoc: `/api/v1/redoc/`

El esquema se valida con `python manage.py spectacular --validate --fail-on-warn` (también en el CI).

Límites (respuesta `429` con `Retry-After`): auditoría pública, login (por IP **y** por username; el de `/admin/` comparte contadores con el de la API), refresco, cierre de sesión, registro, comprobación de invitaciones, subida de fotos (por usuario) y webhooks de entrada; ver las variables `*_THROTTLE_RATE`. La IP del cliente se toma de `X-Forwarded-For` según `NUM_PROXIES`. Los contadores viven en la caché: en producción define `REDIS_URL` para que sean compartidos entre procesos.

---

## Generación de PDF asíncrona (Celery + Redis)

El endpoint `claim-report` ya no bloquea el worker HTTP durante la firma X.509. El flujo es:

1. El admin llama a `GET /inspecciones/{id}/claim-report/`.
2. Si el PDF ya está generado (`pdf_estado=LISTO`), se descarga directamente.
3. Si no, el backend encola la tarea Celery y devuelve **202 Accepted** con un `task_id`.
4. El frontend sondea `GET /inspecciones/{id}/claim-report-status/` hasta que `pdf_listo=true`.
5. Una segunda llamada a `claim-report/` descarga el fichero.

El worker reintenta la generación hasta 3 veces (intervalo 60 s) si falla. Tras 5 minutos sin completarse, la tarea expira y `pdf_estado` pasa a `ERROR`.

### Arranque local con Redis

```bash
# Terminal 1 — Redis (requiere Redis instalado)
redis-server

# Terminal 2 — Worker Celery
source .env/bin/activate
cd checkIt
celery -A core worker --loglevel=info
```

### Manifiesto Merkle por inspección

Al pasar una inspección a `COMPLETADA` se congela su manifiesto (versión 3, ADR-005 y ADR-008): una hoja por evidencia, ordenadas por id, que sella el SHA-256 de la foto junto con lo que declaró el operario (`estancia`, `descripcion`, `punto`, `capturada_en`) y una sal aleatoria de 16 bytes; una hoja con el número de la inspección, el de su propiedad, el tipo (entrada, salida o sin especificar) y, en una salida, el número y la raíz de la inspección con la que se compara; y, si hay checklist, una última hoja lo sella. La raíz de la referencia solo se incluye si ya tiene sello de tiempo; si no, va a `null` y la inspección se completa igual. El byte inicial de cada hoja (`0x01` foto, `0x02` checklist, `0x03` inspección) separa los tipos, y la raíz es la de su árbol Merkle (RFC 6962: prefijo `0x00` en hojas y `0x01` en nodos). La referencia del formato es `inspecciones/services/verificador_paquete.py`, que viaja en el paquete como `verificar.py`. Los manifiestos v1 (solo el hash de cada foto) y v2 (sin la hoja de la inspección) se siguen leyendo y verificando. Sellar los datos declarados prueba que no cambiaron después, no que sean ciertos: `capturada_en` sigue siendo la hora del dispositivo, sin certificar. Solo se sella la raíz, con la TSA de `TSA_MANIFIESTO_*`: un sello por inspección en vez de uno por foto. El manifiesto y su token se guardan en la inspección y el PDF muestra la raíz, la hora certificada y si el sello es cualificado. El congelado ocurre en la misma transacción que el cambio de estado y bloquea la fila de la inspección, así que una subida simultánea o entra en el manifiesto o recibe `409`: una inspección completada no admite evidencias nuevas. Si un administrador la reabre, el manifiesto sellado se archiva en `manifiestos_anteriores` y el siguiente completado congela y sella uno nuevo. Cada foto se puede probar después con su ruta de inclusión (`inspecciones/services/merkle.py`).

Cada token TSA, de foto o de manifiesto, se verifica antes de guardarlo: nonce, hash sellado y firma (contra `TSA_CERT` / `TSA_MANIFIESTO_CERT` si están definidos).

El hash de cada foto lo calcula el servidor sobre los bytes que guarda. Si el cliente envía `hash_sha256` y no coincide, la subida se rechaza con `400`. Así, lo que se sella es siempre lo que queda guardado.

Antes de sellarla, el servidor comprueba que la foto se puede abrir y que es un JPEG, PNG, WebP o HEIC. Responde `400` si está dañada, si no es de esos formatos o si pasa de 60 millones de píxeles (25 en PNG y WebP; menos si es un JPEG progresivo o tiene transparencia, que gastan más memoria): son los mismos límites con los que el acta la muestra. De un HEIC solo se mira la cabecera, y el acta no lo muestra; el original va en el paquete probatorio. La foto se guarda tal como llega, sin recodificarla, con la extensión de su formato real aunque el cliente declare otro.

**Tres horas por foto** (#29). El sello marca la subida, no la captura, así que cada evidencia guarda tres horas distintas y el PDF y el paquete dicen quién da cada una:

| Campo | Quién la da | Qué prueba |
| --- | --- | --- |
| `capturada_en` | El dispositivo (campo opcional de la subida, ISO 8601 con zona) | Nada por sí sola: el reloj del móvil se puede cambiar. Se rechaza si va más de 5 min por delante del servidor o es anterior a 2000 |
| `fecha_captura` | El servidor de CheckIt al recibir la foto | Cuándo llegó |
| `tsa_timestamp` | La TSA (RFC 3161) | Que la foto ya existía a esa hora |

El PDF y `expediente.json` (`avisos_hora`) marcan la hora del dispositivo si es anterior al inicio de la inspección o posterior a la recepción. La app manda `capturada_en` desde el `lastModified` del archivo que crea la cámara (no lo manda para un archivo elegido de la galería, cuyo `lastModified` no es la hora de la foto), y la conserva en la cola offline: una foto hecha sin cobertura y subida horas después muestra las dos horas, en vez de aparentar que se hizo al subirla.

### Paquete probatorio

`GET /inspecciones/{id}/paquete-probatorio/` devuelve `CheckIt_Expediente_{id}.zip`, pensado para un abogado, un perito o una aseguradora. Se puede verificar sin CheckIt:

| Archivo | Contenido |
|---|---|
| `informe_firmado.pdf` | Acta firmada (PAdES-B-T). En una salida con referencia, compara los puntos del checklist con lo sellado en la otra inspección y enseña las fotos de los daños lado a lado; las originales de la referencia no van en este paquete |
| `evidencias/NNN_ev{id}.*` | Foto original, con los mismos bytes que se sellaron |
| `evidencias/NNN_ev{id}.tst` | Sello RFC 3161 de la foto (`TimeStampToken`), si lo tiene |
| `evidencias/NNN_ev{id}.prueba.json` | Ruta de inclusión de la foto hasta la raíz del manifiesto |
| `manifiesto/manifiesto.json` y `raiz.tst` | Manifiesto congelado y sello de su raíz |
| `manifiestos_anteriores/` | Manifiestos sellados antes de reabrir la inspección |
| `certificados_tsa/` | Certificados de TSA fijados en `TSA_CERT` / `TSA_MANIFIESTO_CERT`, si los hay |
| `expediente.json`, `LEEME.txt` | Resumen e instrucciones de verificación (comandos de `openssl ts -verify`) |
| `verificar.py` | Script que solo usa la biblioteca estándar: comprueba hashes, raíz e inclusión |
| `SHA256SUMS` | Hash de cada archivo (`sha256sum -c SHA256SUMS`) |

Para generarlo, la inspección tiene que estar completada, con el manifiesto sellado y el PDF listo. Si falta algo, el endpoint responde `409` con el motivo; si el almacén de archivos no responde, `503` con un mensaje de reintento, sin hablar de integridad. Se construye bajo demanda y no se guarda. Antes de entregarlo se recalcula el hash de cada foto: si alguna no coincide con el manifiesto sellado, responde `409` y registra un error. El PDF tiene que llevar la raíz vigente (`pdf_manifiesto_raiz`): al reabrir una inspección, su PDF vuelve a `PENDIENTE`. `verificar.py` también comprueba que cada `.tst` sella la raíz o la foto que le corresponde. Recalcula además la raíz de cada manifiesto archivado, y exige que los hashes, las raíces y las horas de sello de `expediente.json` sean los reales; el resto de ese archivo (avisos, dirección de la TSA, `fecha_captura`…) es informativo. La firma de los sellos se comprueba con `verificar_sellos.sh` (openssl). El `LEEME.txt` solo habla de sello cualificado cuando lo es (`TSA_MANIFIESTO_CUALIFICADA`).

### Re-sellado TSA periódico (Celery beat)

Si FreeTSA falla o supera el timeout, la evidencia se guarda sin sello (modo degradado). La tarea `inspecciones.tasks.resellar_evidencias_pendientes` se ejecuta cada 10 minutos (`CELERY_BEAT_SCHEDULE`) y reintenta el sellado de las evidencias con hash y sin `tsa_token`, y después el de los manifiestos de inspecciones completadas que siguen sin sello, en lotes de `TSA_RESELLO_BATCH_SIZE`, con pausa entre peticiones y corte tras varios fallos consecutivos (para no martillear a FreeTSA si está caído). Un fallo individual se registra en el log y no interrumpe el lote. Un lock en caché evita ejecuciones solapadas. Requiere un planificador beat; la opción recomendada es embeberlo en el worker existente (una sola instancia):

```bash
celery -A core worker -B --loglevel=info
```

Alternativa con proceso separado:

```bash
celery -A core beat --loglevel=info
```

El `Procfile` incluye el proceso `beat` como alternativa documentada. Render **no** lee el `Procfile`: allí el comando se define en el Start command de cada servicio.

### Despliegue en Render

Configuración actual de producción (servicio web con *Root Directory* `checkIt`):

| Ajuste | Valor |
|---|---|
| Pre-Deploy Command | incluye `python manage.py migrate` |
| Start Command | `bash start.sh` (Celery con beat y gunicorn; ver abajo) |
| Health Check Path | `/healthz` |
| `PYTHON_VERSION` | `3.11.9` (también fijado en `checkIt/.python-version`; la variable tiene prioridad) |
| `REDIS_URL` | *Internal URL* de un **Key Value** de Render (plan gratuito, misma región que el web) |
| `NUM_PROXIES` | `2` |

Celery (con beat embebido, `-B`) corre **dentro del servicio web** porque los Background Workers de Render no tienen plan gratuito. Las tareas van de una en una en un proceso aparte (`--pool=prefork --concurrency=1`): así se aplican sus límites de tiempo, que `--pool=solo` ignora, y una tarea colgada no bloquea las demás. `--max-memory-per-child` cambia ese proceso por uno nuevo si una tarea lo dejó con más de 130 MB (un acta lo deja en unos 150), para no agotar los 512. `core/celery.py` hace que los procesos compartan el código ya cargado. La web atiende hasta 4 peticiones a la vez (`gthread`) y suelta la que pasa 20 s sin que el cliente envíe o acepte nada (`gunicorn.conf.py`), pero decodifica las fotos de una en una (`core/images.py`), porque cada una puede pedir 150 MB. Para no quedarse con esa memoria, `start.sh` fija las variables `MALLOC_*` de la web y los hilos comparten la definición de S3 (`core/storage.py`). Limitaciones: comparte memoria con gunicorn y se duerme con el servicio web en el plan gratuito.

**Si Celery se cae** (como el 4 nov, cuando `kombu` 5.7.0 lo tumbó y la web siguió «live»):

- `checkIt/start.sh` arranca Celery y **espera a que avise de que está listo** (señal `worker_ready`) antes de arrancar gunicorn. Si Celery muere antes (el caso de `kombu`), sale con error sin abrir el puerto: en un deploy, Render lo da por fallido y **mantiene la versión anterior**. Si solo tarda (Redis caído y Celery reintentando), tras `CHECKIT_ESPERA_CELERY_SEG` (60 s) arranca la web igualmente y lo deja en el log: la web no queda como rehén de Redis.
- Ya en marcha, si **cualquiera** de los dos termina, para el otro y sale con error: Render reinicia la instancia. Reenvía `SIGTERM` para el apagado normal. Si muriera solo el beat (va dentro del worker con `-B`), el script no lo vería: lo cubre el latido.
- `GET /healthz` (Health Check Path) solo dice que Django responde: no mira la BD ni Celery, porque con una sola instancia un fallo de esos sacaría la web entera del tráfico y la reiniciaría en bucle. Responde aunque el Host no esté en `ALLOWED_HOSTS`.
- `GET /healthz/celery` cubre lo que no muere (worker colgado, broker perdido): el beat lanza la tarea `core.latido` cada `SALUD_LATIDO_SEG` (120 s) y la tarea comprueba antes la conexión a la BD, y la ruta da **503** si el último latido tiene más de `SALUD_LATIDO_MAX_SEG` (600 s: con un solo proceso de tareas un PDF de hasta 300 s retrasa el latido; nunca menos de dos latidos), si no hay ninguno o si Redis no responde (la caché tiene timeout de socket de 2 s, como el broker). Respuesta: `{"celery": "ok" | "atrasado" | "sin_latido" | "cache_no_responde", "segundos_desde_latido": n}`. **Un monitor externo** (UptimeRobot, Better Stack…) la consulta cada 5 min y avisa por correo: es la única pieza que avisa; las otras dos se recuperan solas.

Las dos rutas las sirve `core.salud.SaludMiddleware`, el primero de la lista: sin autenticación, sin throttle (que también usa Redis), fuera de OpenAPI y con `Cache-Control: no-store` y `nosniff`. En local sin `REDIS_URL` la caché es de memoria por proceso: la web no ve el latido del worker y `/healthz/celery` da siempre `sin_latido`. Con clientes reales, mover Celery a un **Background Worker** (mismo Build Command y variables, Start Command `celery -A core worker -B --loglevel=info`, **una sola instancia** para no duplicar beat) y dejar el web en `gunicorn core.wsgi`.

### Errores en Sentry

Backend y frontend envían los errores y el 10 % de las trazas a Sentry (plan gratuito, región UE), solo si hay DSN: `SENTRY_DSN` en Render y `VITE_SENTRY_DSN` en Vercel (proyectos `checkit-server` y `checkit-frontend`). Sin Session Replay: grabaría las fotos de las inspecciones.

Sin datos personales, comprobado por `core/tests_observabilidad.py` con un error real que lleva de todo:

- **Backend** (`core/observabilidad.py`): sin usuario, cookies, cabeceras (salvo `Content-Type`), cuerpos, parámetros de las URL, variables locales, valores de las consultas SQL, logs ni mensajes de las excepciones (solo el tipo y la traza); de las peticiones salientes (webhooks, R2), solo el host. Las versiones nuevas del SDK cambian lo que se recoge por defecto: al actualizarlo, pasar ese test.
- **Frontend** (`src/observabilidad.js`): sin IP, cabeceras, cookies ni textos de la consola; las URL de eventos, migas y spans, sin parámetros.
- **Sentry deduce la ciudad de la IP** de quien envía el evento aunque no la guarde: lo quita la regla de *Advanced Data Scrubbing* de cada proyecto `[Remove] [Anything] from [$user.geo.**]`, junto a *Data Scrubber* e *IP Addresses* activados.

Si Sentry no arranca (DSN mal escrito, opción que cambie con el SDK), la aplicación sigue sin él y lo deja en el log.

### Frontend en Vercel: cabeceras de seguridad

`frontend/vercel.json` pone a toda la aplicación una CSP estricta (`'self'`, sin scripts ni estilos en línea), `Referrer-Policy`, `X-Content-Type-Options`, `X-Frame-Options` y `Permissions-Policy`.

- **Si cambia el dominio de la API** (`VITE_API_URL`) o el frontend llama a otro servicio, hay que añadir su origen a `connect-src`; si no, el navegador bloquea esas peticiones. Con `VITE_API_URL` o `VITE_SENTRY_DSN`, el build falla si falta su origen.
- `npx vite preview` responde con las mismas cabeceras, para probar la CSP en local. `npm run dev` no las lleva.
- **Una pantalla nueva** necesita su ruta en `App.jsx` y sus dos `rewrites` en `vercel.json` (con y sin barra final); si faltan, al recargarla daría 404 (`rutas.test.js` lo comprueba). Las direcciones desconocidas reciben `404.html` con un 404 de verdad; sin conexión, la aplicación muestra la misma página.
- Los buscadores solo indexan `/verificar`: el resto lleva `X-Robots-Tag: noindex`. `404.html` y `verificar.html` salen de `index.html` en el build (`paginas.config.js`).
- **Al cambiar de dominio**: `index.html`, `paginas.config.js`, `public/robots.txt` y `public/sitemap.xml`.
- El build mete en `index.html` una huella de las cabeceras: sin ella, el service worker de las apps ya instaladas seguiría sirviendo las antiguas.

---

## Experiencia de uso en panel administrador

La tabla de inspecciones se actualiza sin recargar toda la página:

- Refresco automático cada ~15 segundos (entre 12 y 18, al azar), contados desde que acaba el anterior. Con la pestaña oculta se detiene.
- Refresco al volver el foco a la pestaña.
- Refresco cuando la pestaña pasa a estado visible.

Esto permite ver cambios de estado y disponibilidad del botón de descarga de PDF en tiempo casi real.

---

## Flujo funcional resumido

```text
Admin se da de alta con su invitación
  -> crea propiedades
    -> crea operarios
      -> crea inspecciones
        -> operario sube evidencias (hash SHA-256 + sello TSA)
          -> completa inspección
            -> admin solicita informe (claim-report → 202)
              -> worker Celery genera y firma PDF (X.509)
                -> admin sondea estado (claim-report-status)
                  -> descarga informe cuando pdf_estado=LISTO
```

---

## Marcha atrás y recuperación

Cómo volver a un deploy anterior (Render y Vercel), restaurar Postgres (PITR a una instancia nueva) y qué no tiene copia (R2, cola de Celery): [`docs/recuperacion.md`](docs/recuperacion.md).

---

## CI

GitHub Actions (`.github/workflows/ci.yml`) se ejecuta en cada push y pull request a `master`, sin secretos:

- **Backend**: Python 3.10 y 3.13 (3.10 es el mínimo por `psycopg[binary]==3.3.4`), instala `checkIt/requirements.txt`, ejecuta `makemigrations --check --dry-run` y `manage.py test` (SQLite; Celery y TSA mockeados).
- **Backend** también valida el esquema OpenAPI (`spectacular --validate --fail-on-warn`).
- **Frontend**: Node 20, `npm ci`, `npm run lint -- --max-warnings 0`, `npm run build` y `npm test` (Vitest). El lockfile se regenera con `npx npm@10.8.2 install --package-lock-only` para que siga siendo compatible con el npm de Node 20.
- **Recorrido completo**: `npm run test:e2e` (Playwright), con Python 3.11 y Node 20. Si falla, la traza queda 7 días como artefacto `e2e-traza`.
