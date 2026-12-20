"""Regression: un salto duplicado de YouTube no consume Pedro Navaja."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
source = ROOT / 'app/blueprints/rockola.py'
tree = ast.parse(source.read_text(encoding='utf-8'))
fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
          and node.name == '_avanzar_cola_si_actual')


class Conn:
    def __init__(self):
        self.queue = ['youtube', 'pedro-navaja']
        self.updates = []
        self.commits = 0
        self.reset = 0
        self.concurrent = False

    def execute(self, sql, args):
        assert 'reproducida = FALSE RETURNING id' in sql
        assert args[1] == 'silver'
        self.updates.append(args[0])
        self.row = None
        if args[0] in self.queue and not self.concurrent:
            self.queue.remove(args[0])
            self.row = {'id': args[0]}
        return self

    def fetchone(self):
        return self.row

    def commit(self):
        self.commits += 1


def get_cola(conn, sala_id):
    return [{'id': item} for item in conn.queue]


def reset(conn, sala_id):
    conn.reset += 1


ns = {'_get_cola': get_cola, '_reset_sync': reset}
exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), ns)
advance = ns['_avanzar_cola_si_actual']
conn = Conn()
assert not advance(conn, 'silver', None)
assert not advance(conn, 'silver', 'pedro-navaja')
assert conn.updates == []
assert advance(conn, 'silver', 'youtube')
assert not advance(conn, 'silver', 'youtube')
assert conn.queue == ['pedro-navaja']
assert conn.updates == ['youtube']
assert conn.reset == conn.commits == 1
assert advance(conn, 'silver', 'pedro-navaja')
assert not advance(conn, 'silver', 'pedro-navaja')
assert conn.queue == []
conn = Conn()
conn.concurrent = True
assert not advance(conn, 'silver', 'youtube')
assert conn.reset == conn.commits == 0
print('OK: salto repetido, atrasado, sin ID y carrera concurrente')
