"""Fixed worker operations; the model cannot choose an executable or filesystem path."""
import json
import os
import signal
import sqlite3
import sys
import time
import uuid

stopping = False


def stop(_signum, _frame):
    global stopping
    stopping = True


def ticket(args):
    path = os.getenv('HARNESS_DEMO_TICKET_DB', 'demo-tickets.db')
    with sqlite3.connect(path, timeout=2) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL)')
        conn.execute('INSERT OR IGNORE INTO tickets VALUES (?, ?, ?, ?)',
                     ('TICKET-' + uuid.uuid4().hex[:8].upper(), args['idempotency_key'], args['title'], args['description']))
        row = conn.execute('SELECT id, title, description FROM tickets WHERE idempotency_key = ?', (args['idempotency_key'],)).fetchone()
        if row[1:] != (args['title'], args['description']):
            raise ValueError('idempotency key already used with different ticket data')
        return {'id': row[0], 'title': row[1], 'description': row[2]}


def main():
    signal.signal(signal.SIGTERM, stop)
    data = json.load(sys.stdin)
    args, operation = data['args'], data['operation']
    result = ticket(args) if operation == 'ticket' and args['commit_at'] == 'before' else None
    end = time.monotonic() + args['seconds']
    while time.monotonic() < end:
        if stopping:
            return 130
        time.sleep(min(.05, max(0, end - time.monotonic())))
    if stopping:
        return 130
    if operation == 'ticket' and args['commit_at'] == 'after':
        result = ticket(args)
    print(json.dumps({'result': result if operation == 'ticket' else 'slow task finished'}), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
