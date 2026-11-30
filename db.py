"""Persistência SQLite em centavos, transações ACID e consultas verificáveis."""
import calendar
import contextlib
import re
import sqlite3
import unicodedata
from decimal import Decimal, InvalidOperation
from datetime import datetime, date, timedelta
from config import DB_PATH, TZ


def now():
    return datetime.now(TZ)


def money_to_cents(value):
    s = str(value).strip().replace('R$', '').replace(' ', '')
    if not s or not re.fullmatch(r'[0-9.,]+', s):
        raise ValueError('Valor inválido. Exemplo: 125,90')
    if ',' in s and '.' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    elif ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif s.count('.') > 1 or ('.' in s and len(s.rsplit('.', 1)[1]) == 3):
        s = s.replace('.', '')
    try:
        decimal_value = Decimal(s)
        if not decimal_value.is_finite() or decimal_value <= 0 or decimal_value.as_tuple().exponent < -2:
            raise ValueError('Informe valor positivo com até duas casas decimais.')
        cents = int(decimal_value * 100)
    except InvalidOperation:
        raise ValueError('Valor inválido.') from None
    if cents > 10**13:
        raise ValueError('Valor muito alto.')
    return cents


def brl(cents):
    sign = '-' if cents < 0 else ''
    val = abs(int(cents))
    return f'{sign}R$ {val // 100:,}'.replace(',', '.') + f',{val % 100:02d}'


def parse_date(s):
    return datetime.strptime(s, '%d/%m/%Y').date().isoformat()


def short_date(iso):
    return date.fromisoformat(iso[:10]).strftime('%d/%m/%Y')


def _norm_ascii(text):
    return re.sub(
        r'[^a-z0-9]+',
        ' ',
        unicodedata.normalize('NFKD', str(text or '').lower()).encode('ascii', 'ignore').decode('ascii'),
    ).strip()


@contextlib.contextmanager
def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA busy_timeout=5000')
    c.execute('PRAGMA synchronous=NORMAL')
    c.execute('PRAGMA temp_store=MEMORY')
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS recurring_bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                day INTEGER NOT NULL CHECK(day BETWEEN 0 AND 30),
                active INTEGER NOT NULL DEFAULT 1,
                last_generated TEXT,
                weekday INTEGER CHECK(weekday IS NULL OR weekday BETWEEN 0 AND 6)
            );
            CREATE TABLE IF NOT EXISTS debts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                original_amount INTEGER NOT NULL CHECK(original_amount > 0),
                paid_amount INTEGER NOT NULL DEFAULT 0 CHECK(paid_amount >= 0 AND paid_amount <= original_amount),
                due_date TEXT NOT NULL,
                created_at TEXT NOT NULL,
                monthly_cap INTEGER,
                recurring_id INTEGER REFERENCES recurring_bills(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL CHECK(kind IN ('receita','despesa')),
                amount INTEGER NOT NULL CHECK(amount > 0),
                category TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                occurred_at TEXT NOT NULL,
                debt_id INTEGER REFERENCES debts(id)
            );
            CREATE TABLE IF NOT EXISTS debt_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                debt_id INTEGER NOT NULL REFERENCES debts(id),
                transaction_id INTEGER NOT NULL REFERENCES transactions(id),
                amount INTEGER NOT NULL CHECK(amount > 0),
                paid_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                due_at TEXT NOT NULL,
                content TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE TABLE IF NOT EXISTS preferences (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS debt_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                debt_id INTEGER NOT NULL REFERENCES debts(id) ON DELETE CASCADE,
                alert_type TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                UNIQUE(debt_id, alert_type)
            );
            CREATE TABLE IF NOT EXISTS fixed_incomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                day INTEGER NOT NULL CHECK(day BETWEEN 1 AND 30),
                category TEXT NOT NULL DEFAULT 'Renda Fixa',
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS expected_incomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                expected_date TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Renda Extra',
                received_tx_id INTEGER REFERENCES transactions(id)
            );
        ''')

        # Migração segura: `recurring_bills` legada (dia 1..28 ou sem weekday)
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='recurring_bills'").fetchone()
        if row and ('BETWEEN 1 AND 28' in row['sql'] or 'weekday' not in row['sql']):
            c.executescript('''
                ALTER TABLE recurring_bills RENAME TO _recurring_bills_old;
                CREATE TABLE recurring_bills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    amount INTEGER NOT NULL CHECK(amount > 0),
                    day INTEGER NOT NULL CHECK(day BETWEEN 0 AND 30),
                    active INTEGER NOT NULL DEFAULT 1,
                    last_generated TEXT,
                    weekday INTEGER CHECK(weekday IS NULL OR weekday BETWEEN 0 AND 6)
                );
                INSERT INTO recurring_bills(id, title, amount, day, active, last_generated)
                    SELECT id, title, amount, day, active, last_generated FROM _recurring_bills_old;
                DROP TABLE _recurring_bills_old;
            ''')

        # Migração segura: colunas `monthly_cap` e `recurring_id` em `debts`
        debt_cols = {r['name'] for r in c.execute('PRAGMA table_info(debts)')}
        if 'monthly_cap' not in debt_cols:
            c.execute('ALTER TABLE debts ADD COLUMN monthly_cap INTEGER')
        if 'recurring_id' not in debt_cols:
            c.execute('ALTER TABLE debts ADD COLUMN recurring_id INTEGER REFERENCES recurring_bills(id) ON DELETE SET NULL')

        if not c.execute("SELECT value FROM preferences WHERE key='debts_recurring_id_migrated'").fetchone():
            recs = c.execute('SELECT id, title FROM recurring_bills ORDER BY id').fetchall()
            for r in recs:
                # Vincula no máximo uma conta por (recurring_id, due_date) para nunca violar o índice único
                seen_dates = set()
                for d_row in c.execute(
                    'SELECT id, due_date FROM debts WHERE recurring_id IS NULL AND title=? ORDER BY id',
                    (r['title'],),
                ).fetchall():
                    if d_row['due_date'] not in seen_dates:
                        c.execute('UPDATE debts SET recurring_id=? WHERE id=?', (r['id'], d_row['id']))
                        seen_dates.add(d_row['due_date'])
            c.execute("INSERT OR IGNORE INTO preferences(key, value) VALUES('debts_recurring_id_migrated', '1')")

        # Migração segura: adiciona FOREIGN KEY + ON DELETE CASCADE em `debt_notifications` legada
        dn_row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='debt_notifications'").fetchone()
        if dn_row and 'REFERENCES' not in dn_row['sql'].upper():
            c.executescript('''
                DELETE FROM debt_notifications WHERE debt_id NOT IN (SELECT id FROM debts);
                ALTER TABLE debt_notifications RENAME TO _debt_notifications_old;
                CREATE TABLE debt_notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    debt_id INTEGER NOT NULL REFERENCES debts(id) ON DELETE CASCADE,
                    alert_type TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    UNIQUE(debt_id, alert_type)
                );
                INSERT OR IGNORE INTO debt_notifications(id, debt_id, alert_type, sent_at)
                    SELECT id, debt_id, alert_type, sent_at FROM _debt_notifications_old;
                DROP TABLE _debt_notifications_old;
            ''')

        # Índices essenciais de performance e integridade (DBA)
        c.executescript('''
            CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(occurred_at);
            CREATE INDEX IF NOT EXISTS idx_tx_kind_date ON transactions(kind, occurred_at);
            CREATE INDEX IF NOT EXISTS idx_tx_debt ON transactions(debt_id) WHERE debt_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_debts_due ON debts(due_date);
            CREATE INDEX IF NOT EXISTS idx_debts_open ON debts(due_date) WHERE original_amount > paid_amount;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_debts_rec_due ON debts(recurring_id, due_date) WHERE recurring_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_dp_debt ON debt_payments(debt_id);
            CREATE INDEX IF NOT EXISTS idx_dp_tx ON debt_payments(transaction_id);
            CREATE INDEX IF NOT EXISTS idx_exp_inc_pending ON expected_incomes(expected_date) WHERE received_tx_id IS NULL;
            CREATE INDEX IF NOT EXISTS idx_reminders ON reminders(due_at, sent_at);
        ''')


def db_health_check():
    """Executa auditoria rápida de integridade do SQLite (integridade, FKs e consistência de pagamentos)."""
    with conn() as c:
        integrity = c.execute('PRAGMA integrity_check').fetchone()[0]
        fk_errors = [dict(r) for r in c.execute('PRAGMA foreign_key_check').fetchall()]
        mismatch = [dict(r) for r in c.execute('''
            SELECT d.id, d.title, d.paid_amount, COALESCE(SUM(dp.amount), 0) AS sum_dp
            FROM debts d LEFT JOIN debt_payments dp ON dp.debt_id = d.id
            GROUP BY d.id
            HAVING d.paid_amount != COALESCE(SUM(dp.amount), 0)
        ''').fetchall()]
        indexes = [r['name'] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%' ORDER BY name"
        ).fetchall()]
    return {
        'ok': integrity == 'ok' and not fk_errors and not mismatch,
        'integrity': integrity,
        'fk_errors': fk_errors,
        'payment_mismatches': mismatch,
        'indexes': indexes,
    }


def _check_date_window(day, years=10):
    """Rejeita datas absurdas (ex.: 0001-01-01 ou 9999-12-31) vindas da IA ou de importação."""
    if abs((day - now().date()).days) > 365 * years:
        raise ValueError('Data fora do intervalo permitido (até 10 anos).')


def insert_transaction(kind, amount, category, description='', occurred_date=None):
    if kind not in ('receita', 'despesa') or amount <= 0 or not category.strip():
        raise ValueError('Lançamento inválido')
    stamp = now().isoformat()
    if occurred_date:
        try:
            day = date.fromisoformat(str(occurred_date))
        except ValueError:
            raise ValueError('Data do lançamento inválida.') from None
        _check_date_window(day)
        current = now()
        stamp = datetime.combine(day, current.timetz().replace(tzinfo=None), tzinfo=TZ).isoformat()
    with conn() as c:
        result = c.execute('''INSERT INTO transactions(kind,amount,category,description,occurred_at)
            VALUES(?,?,?,?,?)''', (kind, amount, category.strip()[:70], description.strip()[:250], stamp))
        return result.lastrowid


def add_debt(amount, due_date, title, monthly_cap=None):
    if amount <= 0 or not title.strip():
        raise ValueError('Conta inválida')
    _check_date_window(date.fromisoformat(due_date))
    cap_val = int(monthly_cap) if monthly_cap is not None else None
    with conn() as c:
        cur = c.execute(
            '''INSERT INTO debts(title,original_amount,due_date,created_at,monthly_cap)
               VALUES(?,?,?,?,?)''',
            (title.strip()[:180], amount, due_date, now().isoformat(), cap_val),
        )
        return cur.lastrowid


def _next_month_due(due_iso):
    """Avança uma data AAAA-MM-DD para o mesmo dia do mês seguinte (ajustando fim do mês)."""
    dt = date.fromisoformat(str(due_iso)[:10])
    ny, nm = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    max_d = calendar.monthrange(ny, nm)[1]
    return date(ny, nm, min(dt.day, max_d)).isoformat()


def pay_debt(debt_id, amount, occurred_date=None):
    """Pagamento e despesa ocorrem na MESMA transação, sem dupla contagem.
    Se for pagamento parcial de conta que vence até o mês do pagamento, avança o vencimento para o mês seguinte."""
    if amount <= 0: raise ValueError('O valor precisa ser positivo.')
    stamp = now().isoformat()
    if occurred_date:
        day = date.fromisoformat(str(occurred_date))
        _check_date_window(day)
        current = now()
        stamp = datetime.combine(day, current.timetz().replace(tzinfo=None), tzinfo=TZ).isoformat()
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        d = c.execute('SELECT * FROM debts WHERE id=?', (debt_id,)).fetchone()
        if not d: raise ValueError('Dívida não encontrada.')
        pending = d['original_amount'] - d['paid_amount']
        if amount > pending: raise ValueError(f'Valor acima do restante: {brl(pending)}.')
        remaining = pending - amount
        new_due = d['due_date']
        if remaining > 0 and str(d['due_date'])[:7] <= stamp[:7]:
            new_due = _next_month_due(d['due_date'])
            c.execute('DELETE FROM debt_notifications WHERE debt_id=?', (debt_id,))
        c.execute('UPDATE debts SET paid_amount=paid_amount+?, due_date=? WHERE id=?', (amount, new_due, debt_id))
        tx = c.execute('''INSERT INTO transactions(kind,amount,category,description,occurred_at,debt_id)
            VALUES ('despesa',?,?,?,?,?)''', (amount, 'Pagamento de dívida', d['title'], stamp, debt_id)).lastrowid
        c.execute('''INSERT INTO debt_payments(debt_id,transaction_id,amount,paid_at)
            VALUES (?,?,?,?)''', (debt_id,tx,amount,stamp))
        return remaining


def get_debts(open_only=True, month=None):
    clauses = []
    params = []
    if open_only:
        clauses.append('original_amount > paid_amount')
    if month:
        clauses.append('substr(due_date, 1, 7) = ?')
        params.append(month)
    sql = 'SELECT * FROM debts'
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY due_date, id'
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params)]


def get_debt_months():
    """Lista ordenada de meses (AAAA-MM) que possuem contas em aberto."""
    with conn() as c:
        rows = c.execute('''SELECT DISTINCT substr(due_date, 1, 7) AS m FROM debts
                            WHERE original_amount > paid_amount ORDER BY m''').fetchall()
    return [r['m'] for r in rows if r['m']]


def monthly_due_amount(d):
    """Retorna o valor efetivo a pagar no mês para a conta `d`, respeitando `monthly_cap` configurável."""
    rem = d['original_amount'] - d['paid_amount']
    cap = d.get('monthly_cap')
    if cap is not None:
        cap_i = int(cap)
        if cap_i > 0 and rem > cap_i:
            return cap_i
    return rem


def set_debt_monthly_cap(debt_id, cap_cents):
    """Define o teto mensal (R$/mês) para pagamento parcelado contínuo de uma dívida (0 ou None remove o teto)."""
    val = int(cap_cents) if cap_cents and int(cap_cents) > 0 else 0
    with conn() as c:
        d = c.execute('SELECT * FROM debts WHERE id=?', (debt_id,)).fetchone()
        if not d:
            raise ValueError(f'Dívida #{debt_id} não encontrada.')
        c.execute('UPDATE debts SET monthly_cap=? WHERE id=?', (val, debt_id))
        return dict(d, monthly_cap=val)


def find_matching_open_debt(description, category='', amount_cents=None, days_ahead=10):
    """Detecta se uma despesa avulsa corresponde a uma conta aberta próxima do vencimento (ou atrasada),
    evitando contagem dupla (ex.: Combustível avulso x ficha semanal de Combustível)."""
    today = now().date()
    limit_iso = (today + timedelta(days=days_ahead)).isoformat()

    text_norm = _norm_ascii(f'{category} {description}')
    text_words = {w for w in text_norm.split() if len(w) >= 4 and w not in ('conta', 'pagamento', 'para', 'carro', 'moto', 'mensal', 'plano')}
    if not text_words:
        return None

    best = None
    for d in get_debts(open_only=True):
        if d['due_date'] > limit_iso:
            continue
        title_norm = _norm_ascii(d['title'])
        title_words = {w for w in title_norm.split() if len(w) >= 4 and w not in ('conta', 'cartao', 'plano')}
        if not title_words:
            continue
        overlap = text_words & title_words
        if overlap or (title_norm and title_norm in text_norm):
            due_amt = monthly_due_amount(d)
            score = len(overlap) * 10 + (5 if amount_cents and abs(int(amount_cents) - due_amt) <= max(1500, int(due_amt * 0.5)) else 0)
            if best is None or score > best[0] or (score == best[0] and d['due_date'] < best[1]['due_date']):
                best = (score, d)
    return best[1] if best else None


def update_debt(debt_id, new_amount, new_due_date=None, new_title=None):
    """Atualiza o valor total ou vencimento de uma conta/dívida existente."""
    if new_amount <= 0:
        raise ValueError('O valor precisa ser positivo.')
    with conn() as c:
        d = c.execute('SELECT * FROM debts WHERE id=?', (debt_id,)).fetchone()
        if not d:
            raise ValueError(f'Dívida #{debt_id} não encontrada.')
        if new_amount < d['paid_amount']:
            raise ValueError(f"O valor não pode ser menor que o valor já pago ({brl(d['paid_amount'])}).")
        
        due = new_due_date or d['due_date']
        title = (new_title.strip()[:180] if new_title else d['title'])
        c.execute('UPDATE debts SET original_amount=?, due_date=?, title=? WHERE id=?',
                  (new_amount, due, title, debt_id))
        if due != d['due_date']:
            c.execute('DELETE FROM debt_notifications WHERE debt_id=?', (debt_id,))
        return new_amount - d['paid_amount']


def remove_debt(debt_id):
    """Remove uma conta/dívida cadastrada se não tiver pagamentos vinculados."""
    with conn() as c:
        payments = c.execute('SELECT COUNT(*) FROM debt_payments WHERE debt_id=?', (debt_id,)).fetchone()[0]
        if payments > 0:
            raise ValueError(f'Dívida #{debt_id} possui pagamentos vinculados no histórico. Não pode ser excluída.')
        c.execute('DELETE FROM debts WHERE id=?', (debt_id,))


def get_transaction(tx_id):
    with conn() as c:
        row = c.execute('SELECT * FROM transactions WHERE id=?', (tx_id,)).fetchone()
    return dict(row) if row else None


def delete_transaction(tx_id):
    """Apaga um lançamento avulso. Lançamentos ligados a dívidas são protegidos."""
    with conn() as c:
        row = c.execute('SELECT debt_id FROM transactions WHERE id=?', (tx_id,)).fetchone()
        if not row:
            raise ValueError('Lançamento não encontrado.')
        if row['debt_id']:
            raise ValueError('Pagamento de dívida não pode ser apagado por aqui.')
        c.execute('DELETE FROM transactions WHERE id=?', (tx_id,))


def update_transaction(tx_id, amount=None, category=None, description=None, occurred_date=None):
    """Atualiza campos de um lançamento avulso. Pagamentos de dívida continuam protegidos."""
    with conn() as c:
        row = c.execute('SELECT * FROM transactions WHERE id=?', (tx_id,)).fetchone()
        if not row:
            raise ValueError('Lançamento não encontrado.')
        if row['debt_id']:
            raise ValueError('Pagamento de dívida não pode ser editado por aqui; estorne e lance novamente.')
        new_amt = int(amount) if amount is not None else row['amount']
        if new_amt <= 0:
            raise ValueError('O valor precisa ser positivo.')
        new_cat = category.strip()[:70] if category and category.strip() else row['category']
        new_desc = description.strip()[:250] if description is not None and description.strip() else row['description']
        new_stamp = row['occurred_at']
        if occurred_date:
            day = date.fromisoformat(str(occurred_date))
            _check_date_window(day)
            time_part = datetime.fromisoformat(row['occurred_at']).timetz().replace(tzinfo=None)
            new_stamp = datetime.combine(day, time_part, tzinfo=TZ).isoformat()
        c.execute(
            'UPDATE transactions SET amount=?, category=?, description=?, occurred_at=? WHERE id=?',
            (new_amt, new_cat, new_desc, new_stamp, tx_id),
        )
        return dict(c.execute('SELECT * FROM transactions WHERE id=?', (tx_id,)).fetchone())


def refund_debt_payment(tx_id):
    """Estorna um pagamento de dívida de forma atômica, restaurando o saldo da conta."""
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        tx = c.execute('SELECT * FROM transactions WHERE id=?', (tx_id,)).fetchone()
        if not tx:
            raise ValueError('Lançamento não encontrado.')
        debt_id = tx['debt_id']
        if not debt_id:
            raise ValueError('Este lançamento não é um pagamento de dívida.')
        amount = tx['amount']
        c.execute('DELETE FROM debt_payments WHERE transaction_id=?', (tx_id,))
        c.execute('UPDATE debts SET paid_amount=MAX(0, paid_amount-?) WHERE id=?', (amount, debt_id))
        c.execute('DELETE FROM transactions WHERE id=?', (tx_id,))
        d = c.execute('SELECT * FROM debts WHERE id=?', (debt_id,)).fetchone()
        remaining = (d['original_amount'] - d['paid_amount']) if d else 0
        return {'debt_id': debt_id, 'title': d['title'] if d else tx['description'],
                'amount': amount, 'remaining': remaining}


def transaction_exists(kind, amount, category, description, day):
    """Usado pela importação para não duplicar lançamentos idênticos no mesmo dia."""
    with conn() as c:
        return c.execute('''SELECT 1 FROM transactions WHERE kind=? AND amount=? AND category=?
            AND description=? AND substr(occurred_at,1,10)=? LIMIT 1''',
            (kind, amount, category.strip()[:70], description.strip()[:250], day)).fetchone() is not None


def get_transactions(limit=15, offset=0, kind=None):
    clauses = []
    params = []
    if kind in ('receita', 'despesa'):
        clauses.append('kind=?')
        params.append(kind)
    sql = 'SELECT * FROM transactions'
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY substr(occurred_at, 1, 10) DESC, id DESC LIMIT ? OFFSET ?'
    params.extend([int(limit), int(offset)])
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params)]


def get_transactions_by_date(day_iso, kind=None):
    """Retorna todas as movimentações de uma data específica (AAAA-MM-DD)."""
    clauses = ['substr(occurred_at, 1, 10) = ?']
    params = [str(day_iso)[:10]]
    if kind in ('receita', 'despesa'):
        clauses.append('kind=?')
        params.append(kind)
    sql = f"SELECT * FROM transactions WHERE {' AND '.join(clauses)} ORDER BY id ASC"
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params)]


def summary(month=None):
    month = month or now().strftime('%Y-%m')
    if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
        raise ValueError('Mês inválido. Use AAAA-MM.')
    with conn() as c:
        rows = c.execute('''SELECT kind, COALESCE(SUM(amount),0) total
             FROM transactions WHERE substr(occurred_at,1,7)=? GROUP BY kind''', (month,)).fetchall()
        totals = {r['kind']:r['total'] for r in rows}
        alltime = c.execute('''SELECT kind, COALESCE(SUM(amount),0) total
             FROM transactions GROUP BY kind''').fetchall()
        grand = {r['kind']:r['total'] for r in alltime}
        bycategory = [dict(r) for r in c.execute('''SELECT category, SUM(amount) total FROM transactions
                WHERE kind='despesa' AND substr(occurred_at,1,7)=?
                GROUP BY category ORDER BY total DESC LIMIT 8''',(month,))]
    return {'month':month, 'receita':totals.get('receita',0), 'despesa':totals.get('despesa',0),
            'total':grand.get('receita',0)-grand.get('despesa',0), 'categories':bycategory}


def next_month(month):
    d = date.fromisoformat(month + '-01')
    return (date(d.year+1, 1, 1) if d.month == 12 else date(d.year, d.month+1,1)).strftime('%Y-%m')


def get_fixed_incomes(active_only=True):
    sql = 'SELECT * FROM fixed_incomes'
    if active_only:
        sql += ' WHERE active=1'
    sql += ' ORDER BY day, id'
    with conn() as c:
        return [dict(r) for r in c.execute(sql)]


def add_fixed_income(title, amount, day, category='Renda Fixa'):
    if amount <= 0 or not str(title or '').strip():
        raise ValueError('Receita fixa inválida.')
    if not 1 <= int(day) <= 30:
        raise ValueError('Informe o dia do mês entre 1 e 30.')
    with conn() as c:
        return c.execute(
            'INSERT INTO fixed_incomes(title, amount, day, category) VALUES(?, ?, ?, ?)',
            (title.strip()[:180], int(amount), int(day), (category or 'Renda Fixa').strip()[:70]),
        ).lastrowid


def update_fixed_income(inc_id, new_amount):
    if int(new_amount) <= 0:
        raise ValueError('Valor inválido.')
    with conn() as c:
        r = c.execute('SELECT * FROM fixed_incomes WHERE id=?', (inc_id,)).fetchone()
        if not r:
            raise ValueError(f'Receita fixa #{inc_id} não encontrada.')
        c.execute('UPDATE fixed_incomes SET amount=? WHERE id=?', (int(new_amount), inc_id))
        return dict(r, amount=int(new_amount))


def remove_fixed_income(inc_id):
    with conn() as c:
        if c.execute('DELETE FROM fixed_incomes WHERE id=?', (inc_id,)).rowcount == 0:
            raise ValueError(f'Receita fixa #{inc_id} não encontrada.')


def add_expected_income(title, amount, expected_date, category='Renda Extra'):
    """Cadastra uma receita futura pontual (ex.: 13º salário, freela fechado, reembolso)."""
    if int(amount) <= 0 or not str(title or '').strip():
        raise ValueError('Receita futura inválida.')
    day = date.fromisoformat(str(expected_date))
    _check_date_window(day)
    with conn() as c:
        return c.execute(
            'INSERT INTO expected_incomes(title, amount, expected_date, category) VALUES(?, ?, ?, ?)',
            (title.strip()[:180], int(amount), day.isoformat(), (category or 'Renda Extra').strip()[:70]),
        ).lastrowid


def get_expected_incomes(pending_only=True, month=None):
    clauses = []
    params = []
    if pending_only:
        clauses.append('received_tx_id IS NULL')
    if month:
        clauses.append('substr(expected_date, 1, 7) = ?')
        params.append(month)
    sql = 'SELECT * FROM expected_incomes'
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY expected_date, id'
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params)]


def receive_expected_income(exp_id, occurred_date=None):
    """Confirma o recebimento de uma receita agendada: cria a transação e marca como recebida atomicamente."""
    stamp = now().isoformat()
    if occurred_date:
        day = date.fromisoformat(str(occurred_date))
        _check_date_window(day)
        current = now()
        stamp = datetime.combine(day, current.timetz().replace(tzinfo=None), tzinfo=TZ).isoformat()
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT * FROM expected_incomes WHERE id=? AND received_tx_id IS NULL', (exp_id,)).fetchone()
        if not row:
            raise ValueError(f'Receita a receber #{exp_id} não encontrada ou já recebida.')
        tx_id = c.execute(
            'INSERT INTO transactions(kind, amount, category, description, occurred_at) VALUES(?,?,?,?,?)',
            ('receita', row['amount'], row['category'], row['title'], stamp),
        ).lastrowid
        c.execute('UPDATE expected_incomes SET received_tx_id=? WHERE id=?', (tx_id, exp_id))
        return {'tx_id': tx_id, 'title': row['title'], 'amount': row['amount'], 'category': row['category']}


def remove_expected_income(exp_id):
    with conn() as c:
        if c.execute('DELETE FROM expected_incomes WHERE id=? AND received_tx_id IS NULL', (exp_id,)).rowcount == 0:
            raise ValueError(f'Receita a receber #{exp_id} não encontrada.')


def get_variable_budget():
    raw = get_pref('variable_monthly_budget', '0')
    try:
        return max(0, int(raw))
    except (ValueError, TypeError):
        return 0


def set_variable_budget(cents):
    val = max(0, int(cents))
    set_pref('variable_monthly_budget', str(val))
    return val


def insert_reminder(due_iso, content):
    if not content.strip(): raise ValueError('Descrição obrigatória.')
    with conn() as c:
        return c.execute('INSERT INTO reminders(due_at,content) VALUES(?,?)',
                         (due_iso,content.strip()[:300])).lastrowid


def due_reminders():
    """Lembretes vencidos. Compara datas reais (não texto) para não depender do formato salvo."""
    current = now()
    with conn() as c:
        rows = [dict(r) for r in c.execute('SELECT * FROM reminders WHERE sent_at IS NULL ORDER BY due_at')]
    due = []
    for r in rows:
        try:
            if datetime.fromisoformat(r['due_at']) <= current:
                due.append(r)
        except ValueError:
            continue
    return due[:20]


def snooze_reminder(rid, due_iso):
    """Reagenda um lembrete (volta a ficar pendente). Retorna True se existir."""
    with conn() as c:
        return c.execute('UPDATE reminders SET due_at=?, sent_at=NULL WHERE id=?', (due_iso, rid)).rowcount > 0


def mark_reminder(rid):
    with conn() as c:
        c.execute('UPDATE reminders SET sent_at=? WHERE id=? AND sent_at IS NULL',(now().isoformat(),rid))


def get_reminders():
    with conn() as c:
        return [dict(r) for r in c.execute('SELECT * FROM reminders WHERE sent_at IS NULL ORDER BY due_at LIMIT 15')]


def get_reminder(rid):
    with conn() as c:
        row = c.execute('SELECT * FROM reminders WHERE id=? AND sent_at IS NULL', (rid,)).fetchone()
    return dict(row) if row else None


def delete_reminder(rid):
    with conn() as c:
        if c.execute('DELETE FROM reminders WHERE id=? AND sent_at IS NULL', (rid,)).rowcount == 0:
            raise ValueError(f'Lembrete pendente #{rid} não encontrado.')


def set_mode(mode):
    if mode not in ('auto','rapido','avancado','gemini'): raise ValueError('Modo inválido')
    with conn() as c:
        c.execute("INSERT INTO preferences(key,value) VALUES('model_mode',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(mode,))


def get_mode():
    with conn() as c:
        row = c.execute("SELECT value FROM preferences WHERE key='model_mode'").fetchone()
    return row['value'] if row else 'auto'


def remember(role, content):
    with conn() as c:
        c.execute('INSERT INTO messages(role,content,created_at) VALUES(?,?,?)',
                  (role, content[:3000],now().isoformat()))
        # Retenção: mantém só as 500 mensagens mais recentes (a API usa apenas as últimas 6).
        c.execute('DELETE FROM messages WHERE id <= (SELECT MAX(id) FROM messages) - 500')


def last_messages(n=8, max_age_minutes=120):
    """Retorna as últimas `n` mensagens recentes (padrão: últimas 2h) para evitar mistura de assuntos antigos."""
    with conn() as c:
        rows = list(c.execute('SELECT role, content, created_at FROM messages ORDER BY id DESC LIMIT ?', (n,)))
    if max_age_minutes is not None:
        cutoff = now() - timedelta(minutes=max_age_minutes)
        filtered = []
        for row in rows:
            try:
                if datetime.fromisoformat(row['created_at']) >= cutoff:
                    filtered.append({'role': row['role'], 'content': row['content']})
            except ValueError:
                continue
        return list(reversed(filtered))
    return [{'role': row['role'], 'content': row['content']} for row in reversed(rows)]


def clear_messages():
    """Limpa o histórico de conversa da IA sem tocar nos dados financeiros."""
    with conn() as c:
        c.execute('DELETE FROM messages')


def set_profile(profile_dict):
    """Salva metas e diretrizes de renda/planejamento do usuário em preferences."""
    with conn() as c:
        for k, v in profile_dict.items():
            if v is not None and str(v).strip():
                c.execute(
                    "INSERT INTO preferences(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (f'profile_{k}', str(v).strip())
                )


def get_profile():
    """Retorna metas e diretrizes salvas do usuário."""
    with conn() as c:
        rows = c.execute("SELECT key, value FROM preferences WHERE key LIKE 'profile_%'").fetchall()
    return {r['key'][8:]: r['value'] for r in rows}


def get_debts_due_soon():
    """Retorna dívidas abertas com vencimento em 3d, 1d, hoje ou em atraso."""
    today = now().date()
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            'SELECT * FROM debts WHERE original_amount > paid_amount ORDER BY due_date'
        )]
    result = []
    for d in rows:
        due = date.fromisoformat(d['due_date'])
        days_left = (due - today).days
        if days_left == 3 or (days_left == 2 and d['created_at'][:10] < today.isoformat()):
            alert_type = '3d'
        elif days_left == 1:
            alert_type = '1d'
        elif days_left == 0:
            alert_type = 'today'
        elif days_left < 0:
            alert_type = 'overdue'
        else:
            continue
        result.append({**d, 'days_left': days_left, 'alert_type': alert_type,
                        'remaining': monthly_due_amount(d)})
    return result


def was_debt_notified(debt_id, alert_type):
    with conn() as c:
        row = c.execute('SELECT id FROM debt_notifications WHERE debt_id=? AND alert_type=?',
                        (debt_id, alert_type)).fetchone()
    return row is not None


def mark_debt_notified(debt_id, alert_type):
    with conn() as c:
        c.execute('INSERT OR IGNORE INTO debt_notifications(debt_id, alert_type, sent_at) VALUES(?,?,?)',
                  (debt_id, alert_type, now().isoformat()))


def get_pref(key, default=None):
    with conn() as c:
        row = c.execute('SELECT value FROM preferences WHERE key=?', (key,)).fetchone()
    return row['value'] if row else default


def set_pref(key, value):
    with conn() as c:
        c.execute("INSERT INTO preferences(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))


def previous_month(day=None):
    """Mês anterior (AAAA-MM) ao dia informado (padrão: hoje)."""
    day = day or now().date()
    return (day.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')


def month_transactions(month):
    if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
        raise ValueError('Mês inválido. Use AAAA-MM.')
    with conn() as c:
        return [dict(r) for r in c.execute(
            'SELECT id, kind, amount, category, description, occurred_at FROM transactions '
            'WHERE substr(occurred_at,1,7)=? ORDER BY id', (month,))]


def morning_data(days=7):
    """Dados do resumo diário: saldo do mês, contas até `days` dias (e atrasadas) e lembretes de hoje."""
    today = now().date()
    limit = (today + timedelta(days=days)).isoformat()
    debts = [dict(d, remaining=monthly_due_amount(d),
                  days_left=(date.fromisoformat(d['due_date']) - today).days)
             for d in get_debts() if d['due_date'] <= limit]
    reminders = [r for r in get_reminders()
                 if datetime.fromisoformat(r['due_at']).astimezone(TZ).date() == today]
    return {'summary': summary(), 'debts': debts, 'reminders': reminders}


def add_recurring(title, amount, day=0, weekday=None, last_generated=False):
    if amount <= 0 or not title.strip():
        raise ValueError('Conta fixa inválida.')
    if weekday is not None:
        if not 0 <= int(weekday) <= 6:
            raise ValueError('Dia da semana inválido (0=segunda a 6=domingo).')
        day_val = 0
        wk_val = int(weekday)
        last = last_generated if isinstance(last_generated, str) else None
    else:
        if not 1 <= int(day) <= 30:
            raise ValueError('Conta fixa inválida (dia entre 1 e 30).')
        day_val = int(day)
        wk_val = None
        if isinstance(last_generated, str):
            last = last_generated
        else:
            # Se o dia deste mês já passou, a 1ª conta vem só no próximo mês (não nasce atrasada).
            last = now().strftime('%Y-%m') if day_val < now().day else None
    with conn() as c:
        return c.execute('INSERT INTO recurring_bills(title,amount,day,last_generated,weekday) VALUES(?,?,?,?,?)',
                         (title.strip()[:180], amount, day_val, last, wk_val)).lastrowid


def generate_recurring(month=None):
    """Cria a conta do mês para cada conta fixa ativa (vinculada via `recurring_id`). Idempotente."""
    month = month or now().strftime('%Y-%m')
    year, month_num = (int(x) for x in month.split('-'))
    max_day = calendar.monthrange(year, month_num)[1]
    today = now().date()
    created = []
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        rows = c.execute('''SELECT * FROM recurring_bills
            WHERE active=1 AND (last_generated IS NULL OR last_generated < ?)''', (month,)).fetchall()
        for r in rows:
            if r['weekday'] is not None:
                due_dates = [
                    date(year, month_num, d_num).isoformat()
                    for d_num in range(1, max_day + 1)
                    if date(year, month_num, d_num).weekday() == r['weekday']
                    and not (r['last_generated'] is None and month == today.strftime('%Y-%m') and date(year, month_num, d_num) <= today)
                ]
            else:
                due_dates = [f"{month}-{min(int(r['day']), max_day):02d}"]

            for due in due_dates:
                exists = c.execute(
                    'SELECT id FROM debts WHERE (recurring_id=? AND due_date=?) OR (title=? AND due_date=?) LIMIT 1',
                    (r['id'], due, r['title'], due),
                ).fetchone()
                if not exists:
                    cur = c.execute(
                        'INSERT INTO debts(title,original_amount,due_date,created_at,recurring_id) VALUES(?,?,?,?,?)',
                        (r['title'], r['amount'], due, now().isoformat(), r['id']),
                    )
                    created.append(cur.lastrowid)
            c.execute('UPDATE recurring_bills SET last_generated=? WHERE id=?', (month, r['id']))
    return created


def ensure_month_debts(month=None):
    """Garante que as contas fixas do mês atual (e do próximo mês, quando solicitado) existam em `debts`."""
    cur_m = now().strftime('%Y-%m')
    nxt_m = next_month(cur_m)
    target = month or cur_m
    created = generate_recurring(cur_m)
    if target == nxt_m:
        created += generate_recurring(nxt_m)
    return created


def get_recurring(active_only=True):
    sql = 'SELECT * FROM recurring_bills'
    if active_only:
        sql += ' WHERE active=1'
    sql += ' ORDER BY day, id'
    with conn() as c:
        return [dict(r) for r in c.execute(sql)]


def remove_recurring(rec_id):
    with conn() as c:
        if c.execute('DELETE FROM recurring_bills WHERE id=?', (rec_id,)).rowcount == 0:
            raise ValueError(f'Conta fixa #{rec_id} não encontrada.')


def update_recurring(rec_id, new_amount, update_open_debts=True):
    if new_amount <= 0:
        raise ValueError('Valor inválido.')
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        r = c.execute('SELECT * FROM recurring_bills WHERE id=?', (rec_id,)).fetchone()
        if not r:
            raise ValueError(f'Conta fixa #{rec_id} não encontrada.')
        c.execute('UPDATE recurring_bills SET amount=? WHERE id=?', (new_amount, rec_id))
        if update_open_debts:
            c.execute(
                'UPDATE debts SET original_amount=? WHERE (recurring_id=? OR (recurring_id IS NULL AND title=?)) AND paid_amount=0',
                (new_amount, rec_id, r['title']),
            )
        return dict(r, amount=new_amount)


def reset_all():
    """Zera todos os registros financeiros, contas, lembretes, perfil e histórico."""
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        for table in ('debt_payments', 'debt_notifications', 'expected_incomes', 'transactions', 'debts',
                      'recurring_bills', 'fixed_incomes', 'reminders', 'messages', 'preferences'):
            c.execute(f'DELETE FROM {table}')
        c.execute('DELETE FROM sqlite_sequence')


# --- Delegação para o motor de planejamento/projeção (planning.py) ---

def month_spending_breakdown(month=None):
    import planning as _pl
    return _pl.month_spending_breakdown(month)


def fixed_income_status(month):
    import planning as _pl
    return _pl.fixed_income_status(month)


def project_month_debts(target_m, include_overdue=None):
    import planning as _pl
    return _pl.project_month_debts(target_m, include_overdue=include_overdue)


def bills_in_period(start_iso, end_iso):
    import planning as _pl
    return _pl.bills_in_period(start_iso, end_iso)


def cumulative_planning(target_m=None, extra_outflows_by_month=None):
    import planning as _pl
    return _pl.cumulative_planning(target_m, extra_outflows_by_month=extra_outflows_by_month)


def planning():
    import planning as _pl
    return _pl.planning()


def simulate_purchase(total_cents, installments=1, first_due_iso=None):
    import planning as _pl
    return _pl.simulate_purchase(total_cents, installments=installments, first_due_iso=first_due_iso)


def ai_context():
    import planning as _pl
    return _pl.ai_context()
