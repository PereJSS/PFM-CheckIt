# Marcha atrás y recuperación

Qué hacer cuando un deploy sale mal o se pierden datos. Datos de Render comprobados en su
documentación el 8 dic 2026 ([rollbacks](https://render.com/docs/rollbacks),
[copias de Postgres](https://render.com/docs/postgresql-backups)).

| Pieza | Dónde | Copia | Cómo se vuelve atrás |
|---|---|---|---|
| API + Celery | Render, web `PFM-CheckIt` | Artefactos de los últimos deploys | Rollback en Render (apartado 2) |
| Frontend | Vercel | Cada deploy queda guardado | Instant Rollback en Vercel (apartado 3) |
| Base de datos | Render Postgres `checkIt-db` (Basic, de pago) | PITR continuo: 3 días con el workspace Hobby, 7 con Pro | Restaurar a una instancia NUEVA (apartado 4) |
| Fotos y PDF | Cloudflare R2 | **Ninguna** (sin bloqueo ni versionado, ver apartado 5) | No hay |
| Cola de Celery | Render Key Value, plan free, **sin persistencia** | Ninguna | Se rehace sola (apartado 6) |

## 1. Detectar

- Correo de Sentry (prioridad alta): errores del backend y del frontend, y el monitor de
  `/healthz/celery` (incidencia tras ~15 min caído).
- A mano: `https://pfm-checkit.onrender.com/healthz` y `/healthz/celery` deben dar 200.
- Logs de Render (duran 7 días) y la lista de deploys del servicio.

## 2. Volver a la versión anterior del backend

1. Render → servicio `PFM-CheckIt` → **Deploys** → el último deploy bueno → **Rollback** →
   **Rollback to this deploy**. Se despliega su artefacto con **sus** variables de entorno y
   su comando de arranque (si se cambió una variable después, vuelve el valor antiguo).
2. **Un rollback desde el panel desactiva el despliegue automático.** Cuando el arreglo esté
   en master, volver a activarlo: Settings → Auto-Deploy → *After CI checks pass*.
3. **El rollback no deshace migraciones.** Si el deploy malo aplicó alguna y la versión
   anterior no funciona con ella:
   1. **Exportar la base de datos antes** (apartado 4, *Create export*): deshacer una
      migración puede borrar columnas o tablas.
   2. Deshacerla desde la Shell del servicio, con el código malo aún desplegado (es el que
      conoce la migración): `python manage.py migrate <app> <migración_anterior>`, por
      ejemplo `python manage.py migrate integraciones 0005`. Mientras tanto la web sigue
      sirviendo con el esquema a medias: hacer el rollback justo después.
   3. Hacer el rollback.

   Todas las migraciones del proyecto se pueden deshacer (las de datos con
   `RunPython.noop`: la vuelta no toca los datos ya rellenados). Deshacer una que añadió
   columnas o tablas borra lo que se guardó en ellas; lo borrado solo vuelve con la
   exportación o con el apartado 4.
   La `token_blacklist 0013` (llega con Django 5.2) no hace falta deshacerla: no toca la base de datos.
   La `inspecciones` 0018 (tipo y referencia) no hace falta deshacerla: la versión anterior
   funciona con ella, y deshacerla borraría esos datos. Con una excepción: esa versión no
   puede borrar una inspección que sea la referencia de otra (da 500 y no se borra nada).
   La `inspecciones` 0019 (claves de `Idempotency-Key`) sí hay que deshacerla antes, con
   `python manage.py migrate inspecciones 0018`: la versión anterior no conoce la tabla y no
   podría borrar una inspección creada con clave, ni su propiedad (500). Solo se pierden las
   claves. Si el panel ya manda la cabecera, volver atrás también en Vercel, y antes: sin
   este backend, CORS la rechaza y no se pueden crear inspecciones.
4. Render guarda un número limitado de artefactos según el plan del workspace: solo se puede
   volver a deploys recientes.

## 3. Volver a la versión anterior del frontend

Vercel → proyecto → **Deployments** → el último bueno → **Instant Rollback** (o *Promote*).
No hay estado propio en Vercel; la cola de fotos vive en el móvil de cada operario y no se
toca. Si la versión mala cambió el formato de la cola local (IndexedDB), comprobar antes
que la anterior la sigue leyendo.

## 4. Restaurar Postgres

**PITR (lo normal).** Render → base de datos `checkIt-db` → **Recovery** → elegir la hora
(al menos 10 minutos antes de ahora, dentro de la ventana de 3 o 7 días) → nombre de la
instancia nueva → *Copy Existing Settings* → **Start Recovery**.

- **Crea una base de datos nueva**; la original sigue igual. Después:
  1. Comprobar la nueva con `psql` (recuentos de inspecciones, evidencias, usuarios).
  2. En el servicio web, cambiar `DB_HOST` (y, si cambian, `DB_NAME`, `DB_USER`,
     `DB_PASSWORD`) por los de la nueva y desplegar.
  3. Revisar el apartado 7.
  4. Suspender la original unos días antes de borrarla.
- Se pierde todo lo escrito después de la hora elegida. Las fotos subidas a R2 en ese tiempo
  quedan huérfanas en el bucket.
- *Copy Existing Settings* copia también la lista de IP permitidas.

**Exportaciones lógicas.** En **Recovery** → *Create export* (se descarga un `.dir.tar.gz`;
Render las guarda 7 días). Hacer una **antes de cada migración que borre o transforme datos**
y guardarla fuera de Render.

**Nunca borrar la base de datos sin exportarla antes**: Render no guarda las copias de una
instancia borrada.

## 5. Fotos y PDF en R2

Hoy no hay forma de recuperar un objeto borrado o sobrescrito: el bucket no tiene bloqueo
(decisión del 23 nov, a la espera de la validación legal de la retención, E2) y no consta
versionado. Lo que protege la app:

- Los nombres de las fotos los pone el servidor y los PDF se versionan sin borrar los
  anteriores: la app no sobrescribe nada.
- Cada evidencia guarda su SHA-256 en la BD y en el manifiesto sellado: una foto cambiada se
  detecta, pero no se recupera.

Pendiente antes de los pilotos de pago: activar el bloqueo de objetos cuando se cierre E2.

## 6. Redis (cola de Celery) sin persistencia

Si se reinicia, se pierden las tareas que estuvieran en cola. Lo que se rehace solo, desde
la BD:

- Webhooks salientes: el outbox (`EventoSaliente`) y el barrido periódico los reenvían.
- Sellos de tiempo: `resellar_evidencias_pendientes` recoge las evidencias sin sellar.

Lo que no: un PDF que estuviera en cola. El usuario vuelve a pedirlo.

## 7. Comprobar después de cualquier recuperación

1. `/healthz` y `/healthz/celery` dan 200, y el log de Render muestra `celery@… ready`.
2. En los logs, las tareas periódicas terminan (`succeeded`) y no salen errores nuevos.
3. Sentry: ninguna incidencia nueva en `checkit-server` ni en `checkit-frontend`.
4. Inicio de sesión y una inspección de prueba con los usuarios demo (subir una foto y
   descargar el PDF).
5. Si se restauró la BD: avisar a los clientes del piloto de qué ventana de datos se perdió.

## Pendiente de comprobar

- Plan del workspace de Render (Hobby → ventana de 3 días; Pro → 7).
- Si el bucket de R2 tiene el versionado activado.
- Probar una restauración PITR a una instancia nueva antes del primer piloto (y borrarla).
