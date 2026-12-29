"""El worker que arranca start.sh corta una tarea colgada y sigue con las demás.

Con Celery de verdad, en otro proceso, porque es lo que falló: `--pool=solo` acepta los límites
de tiempo de las tareas y no los aplica."""
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# Sin Redis: los mensajes y los resultados van por archivos
_APP = """
import hashlib, os, signal, sys, time, types
from celery import Celery

app = Celery('prueba', broker='filesystem://', backend='file://' + os.path.abspath('resultados'))
app.conf.update(
    broker_transport_options={'data_folder_in': 'cola', 'data_folder_out': 'cola', 'processed_folder': 'cola'},
    worker_prefetch_multiplier=1,
)

@app.task
def pid():
    return os.getpid()

@app.task(soft_time_limit=1, time_limit=20)
def hung():
    time.sleep(60)

@app.task(soft_time_limit=1, time_limit=2)
def deaf():
    # Código en C que no vuelve a Python: el aviso no le llega
    hashlib.pbkdf2_hmac('sha256', b'x', b'y', 2_000_000_000)

@app.task
def heavy():
    len(b'x' * (300 << 20))

# La clase real de las actas, con otra tarea que anota: la de verdad necesita la base de datos
@app.task
def mark(report_id, cut_at):
    with open('marcadas', 'a') as f:
        f.write(f'{report_id} ')

sys.modules['inspecciones.tasks'] = types.ModuleType('inspecciones.tasks')
sys.modules['inspecciones.tasks'].mark_interrupted_report = mark

@app.task(Request='inspecciones.report_request:ReportRequest')
def killed(report_id):
    os.kill(os.getpid(), signal.SIGKILL)  # como hace el sistema al quedarse sin memoria

@app.task(Request='inspecciones.report_request:ReportRequest', soft_time_limit=1, time_limit=2)
def deaf_report(report_id):
    deaf()
"""


class WorkerTimeLimitTest(SimpleTestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.folder = Path(folder)
        for name in ('cola', 'resultados'):
            (self.folder / name).mkdir()
        (self.folder / 'worker_app.py').write_text(_APP)
        # El comando real de start.sh, con otra aplicación
        script = (Path(settings.BASE_DIR) / 'start.sh').read_text()
        command = re.search(r'^CMD_CELERY=\$\{CHECKIT_CMD_CELERY:-celery -A core (.+)\}$', script, re.M)[1]
        self.log = open(self.folder / 'log', 'w+')
        self.addCleanup(self.log.close)
        # Sin los ajustes de Django: el worker intentaría cargarlos
        self.env = {k: v for k, v in os.environ.items() if k != 'DJANGO_SETTINGS_MODULE'}
        self.env['PYTHONPATH'] = str(settings.BASE_DIR)
        worker = subprocess.Popen(
            [sys.executable, '-m', 'celery', '-A', 'worker_app', *shlex.split(command)],
            cwd=self.folder, env=self.env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        self.addCleanup(self._kill, worker)

    def _kill(self, worker):
        try:
            os.killpg(worker.pid, signal.SIGKILL)  # también el beat y el proceso de las tareas
        except ProcessLookupError:
            pass
        worker.wait()

    def _run(self, code):
        script = 'from worker_app import *\n' + textwrap.dedent(code)
        result = subprocess.run(
            [sys.executable, '-c', script], cwd=self.folder, env=self.env, capture_output=True, text=True, timeout=60,
        )
        self.log.seek(0)
        self.assertEqual(result.returncode, 0, result.stderr[-600:] + self.log.read()[-1500:])
        return result.stdout.split()

    def test_a_hung_task_is_cut_and_the_next_one_runs(self):
        out = self._run("""
            pid.delay().get(timeout=20)
            first, second = hung.delay(), deaf.delay()
            pid.delay().get(timeout=15)
            for result in (first, second):
                print(type(result.get(propagate=False)).__name__)
        """)
        self.assertEqual(out, ['SoftTimeLimitExceeded', 'TimeLimitExceeded'])

    def test_the_process_is_replaced_after_using_a_lot_of_memory(self):
        before, same, after = self._run("""
            print(pid.delay().get(timeout=20))
            print(pid.delay().get(timeout=20))
            heavy.delay().get(timeout=20)
            print(pid.delay().get(timeout=20))
        """)
        self.assertEqual(before, same)  # una tarea ligera no lo cambia
        self.assertNotEqual(before, after)

    def test_a_report_whose_process_dies_is_marked(self):
        out = self._run("""
            for result in (killed.delay(7), deaf_report.delay(8)):
                print(type(result.get(timeout=40, propagate=False)).__name__)
            limit = time.time() + 15
            while time.time() < limit and not (os.path.exists('marcadas') and len(open('marcadas').read().split()) == 2):
                time.sleep(0.2)
            print(open('marcadas').read())
        """)
        self.assertEqual(out[:2], ['WorkerLostError', 'TimeLimitExceeded'])
        self.assertEqual(sorted(out[2:]), ['7', '8'])


class TaskLimitsTest(SimpleTestCase):
    def test_every_task_has_time_limits(self):
        from core.celery import app
        app.loader.import_default_modules()
        for name, task in app.tasks.items():
            with self.subTest(task=name):
                soft = task.soft_time_limit or app.conf.task_soft_time_limit
                hard = task.time_limit or app.conf.task_time_limit
                self.assertTrue(soft and hard and soft < hard)
