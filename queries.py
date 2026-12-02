"""Executores determinísticos de consultas no SQLite acionados pelo roteador de IA.

A IA escolhe a ferramenta e os parâmetros (datas, mês, filtro, valor); este módulo
valida os argumentos, consulta o SQLite e calcula/formata os valores com precisão exata.
"""
import re
import unicodedata
from datetime import date

import db


def normalized(text):
    text = unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()


def looks_financial(text):
    plain = normalized(text)
    return bool(
        re.search(
            r'\b(gastei|gasto|despesa|comprei|paguei|pagamento|quitei|recebi|ganhei|salario|renda|receita|'
            r'conta|contas|vencimento|vence|divida|dividas|saldo|relatorio|historico|'
            r'planejamento|orcamento|lembrete|lembr\w*|avis\w*|alarme|notifi\w*|boleto|fatura|cartao|'
            r'aluguel|supermercado|mercado|alimentacao|transporte|juros|financiamento)\b',
            plain,
        )
        or re.search(r'R\$', text, re.I)
        or re.search(r'\b\d+[,.]\d{2}\b', text)
    )


def asks_battery(text):
    words = normalized(text).split()
    return 'bateria' in words and len(words) <= 6 and not looks_financial(text)


def _valid_iso_date(val):
    if not val:
        return None
    s = str(val).strip()[:10]
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _valid_month(val):
    if not val:
        return None
    s = str(val).strip()
    if s == 'all':
        return 'all'
    return s if re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', s) else None


def _valid_kind(val):
    s = str(val or '').strip().lower()
    return s if s in ('receita', 'despesa') else None


def parse_simulation_request(text):
    """Usado pelo fluxo interativo do botão '🧮 Simular gasto' (ex.: '150' ou '300 em 3x dia 20')."""
    raw = str(text or '').strip()
    plain = normalized(raw)
    if not re.search(r'\b(posso\s+(?:gastar|comprar|pagar|parcelar)|se\s+(?:eu\s+)?(?:gastar|comprar|parcelar)|simul\w*)\b', plain):
        return None

    installments = 1
    m_inst = re.search(r'\b(\d{1,2})\s*(?:x|vezes|parcelas?)\b', plain)
    rest = raw
    if m_inst:
        installments = max(1, min(48, int(m_inst.group(1))))
        rest = re.sub(r'\b(?:em\s+)?\d{1,2}\s*(?:x|vezes|parcelas?)\b', ' ', rest, count=1, flags=re.I)

    first_due = None
    m_dt = re.search(r'\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b', rest)
    if m_dt:
        yr_s = m_dt.group(3) or str(db.now().year)
        try:
            first_due = db.parse_date(f'{int(m_dt.group(1)):02d}/{int(m_dt.group(2)):02d}/{yr_s}')
            rest = (rest[:m_dt.start()] + ' ' + rest[m_dt.end():]).strip()
        except ValueError:
            first_due = None
    else:
        m_day = re.search(r'\bdia\s+(\d{1,2})\b', rest, re.I)
        if m_day:
            d_n = int(m_day.group(1))
            if 1 <= d_n <= 30:
                today = db.now().date()
                cand_m = today.strftime('%Y-%m') if d_n >= today.day else db.next_month(today.strftime('%Y-%m'))
                first_due = f'{cand_m}-{d_n:02d}'
                rest = (rest[:m_day.start()] + ' ' + rest[m_day.end():]).strip()

    m_amt = re.search(r'(?:r\$\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[,.]\d{1,2})?)', rest, re.I)
    if not m_amt:
        return None
    try:
        amount_cents = db.money_to_cents(m_amt.group(1))
    except ValueError:
        return None
    return amount_cents, installments, first_due


def format_simulation_result(sim):
    total_br = db.brl(sim['total_cents'])
    if sim['installments'] > 1:
        head = f'🧮 *SIMULAÇÃO: {total_br} em {sim["installments"]}x de ~{db.brl(sim["parts"][0][1])}*'
    else:
        head = f'🧮 *SIMULAÇÃO: Gasto à vista de {total_br}*'
    if sim['safe']:
        verdict = '✅ *Resultado:* CABE no seu fluxo cronológico sem deixar nenhum dia negativo nos próximos 4 meses!'
    elif not sim['worsens_shortage']:
        verdict = '⚠️ *Resultado:* O gasto não piora a falta de caixa já existente, mas seu fluxo já está apertado.'
    else:
        verdict = '🚨 *Resultado: ATENÇÃO!* Esse gasto deixa (ou aprofunda) o caixa NEGATIVO no meio do mês!'

    lines = [head, verdict, '']
    for m in sim['months']:
        m_br = f'{m["month"][5:]}/{m["month"][:4]}'
        flag = '🚨' if m['after_shortage'] > 0 else '✅'
        lines.append(
            f'{flag} *{m_br}:* menor saldo `{db.brl(m["after_min"])}` em `{db.short_date(m["after_min_date"])[:5]}` '
            f'*(antes: {db.brl(m["before_min"])})* | final: `{db.brl(m["after_closing"])}`'
        )
    lines.append('\n*(Simulação baseada em contas comprometidas + receitas previstas; nada foi salvo.)*')
    return '\n'.join(lines)


def format_period_bills(start_iso, end_iso, label=None):
    """Formata TODAS as contas a pagar (fixas + parcelas/avulsas juntas) em [start_iso, end_iso]."""
    cur_m = db.now().strftime('%Y-%m')
    next_m = db.next_month(cur_m)
    db.ensure_month_debts(cur_m)
    if start_iso[:7] <= next_m <= end_iso[:7]:
        db.ensure_month_debts(next_m)

    res = db.bills_in_period(start_iso, end_iso)
    lbl = label or f'{db.short_date(res["start"])} a {db.short_date(res["end"])}'
    items = res['items']
    overdue = res.get('overdue_items') or []
    overdue_tot = res.get('overdue_total') or 0
    if not items and not overdue:
        return f'📅 *CONTAS A PAGAR ({lbl}):*\n\n🎉 Nenhuma conta (fixa ou avulsa) vencendo nesse período.'

    lines = [f'📅 *CONTAS A PAGAR ({lbl}) — fixas + parcelas:*\n']
    if not items:
        lines.append('🎉 Nenhuma conta vencendo dentro desse intervalo.')
    for it in items:
        is_fixed = bool(it.get('recurring_id'))
        badge = '🔁' if is_fixed else '📌'
        tag = ' _(fixa prevista)_' if (it['projected'] and it['id'] is None) else (f' *#{it["id"]}*' if it['id'] else '')
        due_br = db.short_date(it['due_date'])[:5]
        if it['monthly_due'] < it['remaining']:
            lines.append(f'{badge}{tag} *{it["title"]}* — `{db.brl(it["monthly_due"])}` _(saldo {db.brl(it["remaining"])})_ | 🗓 `{due_br}`')
        else:
            lines.append(f'{badge}{tag} *{it["title"]}* — `{db.brl(it["monthly_due"])}` | 🗓 `{due_br}`')

    if overdue:
        lines.append('')
        lines.append(f'⚠️ *EM ATRASO (vencidas antes de {db.short_date(res["start"])}):*')
        for it in overdue:
            badge = '🔁' if it.get('recurring_id') else '📌'
            tag = f' *#{it["id"]}*' if it.get('id') else ''
            lines.append(f'🔴 {badge}{tag} *{it["title"]}* — `{db.brl(it["monthly_due"])}` | venceu `{db.short_date(it["due_date"])}`')

    lines.append('')
    lines.append(f'📆 *Total no período:* `{db.brl(res["total"])}` ({len(items)} conta(s))')
    if res['fixed_total'] and res['non_fixed_total']:
        lines.append(f'  ↳ Fixas: `{db.brl(res["fixed_total"])}` | Parcelas/avulsas: `{db.brl(res["non_fixed_total"])}`')
    if overdue:
        lines.append(f'⚠️ *Atrasadas em aberto:* `{db.brl(overdue_tot)}` ({len(overdue)} conta(s))')
        lines.append(f'💰 *Total geral (período + atrasadas):* `{db.brl(res["total_with_overdue"])}`')
    return '\n'.join(lines)


def format_overdue_bills():
    """Lista exclusivamente contas/dívidas em aberto já vencidas (due_date < hoje)."""
    today_dt = db.now().date()
    today_iso = today_dt.isoformat()
    overdue = [d for d in db.get_debts(open_only=True) if d['due_date'] < today_iso]
    if not overdue:
        return '✅ Parabéns! Você não tem nenhuma conta atrasada em aberto.'
    lines = [f'🚨 *CONTAS ATRASADAS EM ABERTO (antes de {db.short_date(today_iso)}):*\n']
    total = 0
    for d in overdue:
        amt = db.monthly_due_amount(d)
        total += amt
        days_late = (today_dt - date.fromisoformat(d['due_date'])).days
        badge = '🔁' if d.get('recurring_id') else '📌'
        lines.append(
            f'🔴 {badge} *#{d["id"]}* *{d["title"]}* — `{db.brl(amt)}` | '
            f'venceu `{db.short_date(d["due_date"])}` _({days_late} dia(s) de atraso)_'
        )
    lines.append('')
    lines.append(f'📆 *Total atrasado em aberto:* `{db.brl(total)}` ({len(overdue)} conta(s))')
    return '\n'.join(lines)


def format_day_transactions(day_iso, kind=None):
    rows = db.get_transactions_by_date(day_iso, kind=kind)
    day_br = db.short_date(day_iso)
    if not rows:
        lbl = ('nenhuma despesa/pagamento registrado' if kind == 'despesa'
               else 'nenhuma receita registrada' if kind == 'receita'
               else 'nenhuma movimentação registrada')
        return f'📅 *{day_br}*: {lbl} no banco nessa data.'
    title = (f'📅 *DESPESAS/PAGAMENTOS EM {day_br}:*' if kind == 'despesa'
             else f'📅 *RECEITAS EM {day_br}:*' if kind == 'receita'
             else f'📅 *MOVIMENTAÇÕES EM {day_br}:*')
    lines = [title, '']
    tot_in = tot_out = 0
    for t in rows:
        emoji = '➕' if t['kind'] == 'receita' else '➖'
        if t['kind'] == 'receita':
            tot_in += t['amount']
        else:
            tot_out += t['amount']
        lines.append(f'{emoji} *#{t["id"]}* `{db.brl(t["amount"])}` | {t["category"]} — {t["description"]}')
    lines.append('')
    if kind != 'despesa' and tot_in:
        lines.append(f'🟢 *Total recebido:* `{db.brl(tot_in)}`')
    if kind != 'receita' and tot_out:
        lines.append(f'🔴 *Total gasto/pago:* `{db.brl(tot_out)}`')
    return '\n'.join(lines)


def format_last_transaction(kind=None):
    sql = 'SELECT * FROM transactions' + (' WHERE kind=?' if kind else '') + ' ORDER BY substr(occurred_at,1,10) DESC, id DESC LIMIT 1'
    with db.conn() as c:
        row = c.execute(sql, (kind,) if kind else ()).fetchone()
    label = 'receita' if kind == 'receita' else ('despesa' if kind == 'despesa' else 'movimentação')
    if not row:
        return f'📭 Nenhuma {label} registrada no banco até o momento.'
    emoji = '➕' if row['kind'] == 'receita' else '➖'
    return (
        f'💰 *Última {label} registrada no banco:*\n'
        f'{emoji} *#{row["id"]}* {db.short_date(row["occurred_at"])} — `{db.brl(row["amount"])}`\n'
        f'🏷️ {row["category"]} — {row["description"]}'
    )


def format_transactions_summary(start_iso, end_iso, kind='despesa', term=None):
    s_iso, e_iso = (end_iso, start_iso) if end_iso < start_iso else (start_iso, end_iso)
    with db.conn() as c:
        rows = c.execute(
            'SELECT amount, category, description FROM transactions '
            'WHERE kind=? AND substr(occurred_at,1,10) >= ? AND substr(occurred_at,1,10) <= ?',
            (kind, s_iso, e_iso),
        ).fetchall()
    if term:
        t_norm = normalized(term)
        rows = [r for r in rows if t_norm in normalized(r['category']) or t_norm in normalized(r['description'])]
    verb_lbl = 'recebeu' if kind == 'receita' else 'gastou'
    term_lbl = f' com *{str(term).strip()}*' if term else ''
    period_lbl = f'em {db.short_date(s_iso)}' if s_iso == e_iso else f'de {db.short_date(s_iso)} a {db.short_date(e_iso)}'
    total = sum(int(r['amount']) for r in rows)
    return f'📊 Você {verb_lbl}{term_lbl} {period_lbl}: `{db.brl(total)}` ({len(rows)} lançamento(s)).'


def format_bill_status(term, month=None):
    term_clean = str(term or '').strip()
    t_norm = normalized(term_clean)
    if not t_norm or len(t_norm) < 2:
        return None
    target_m = _valid_month(month)
    if not target_m or target_m == 'all':
        target_m = db.now().strftime('%Y-%m')
    m_br = f'{target_m[5:]}/{target_m[:4]}'
    with db.conn() as c:
        all_month_debts = [dict(r) for r in c.execute(
            '''SELECT d.*, MAX(dp.paid_at) AS paid_at
               FROM debts d LEFT JOIN debt_payments dp ON dp.debt_id = d.id
               WHERE substr(d.due_date,1,7)=? OR substr(dp.paid_at,1,7)=?
               GROUP BY d.id ORDER BY d.due_date, d.id''',
            (target_m, target_m),
        )]
        month_txs = [dict(r) for r in c.execute(
            "SELECT * FROM transactions WHERE kind='despesa' AND substr(occurred_at,1,7)=? ORDER BY occurred_at DESC",
            (target_m,),
        )]
    matched_debts = [d for d in all_month_debts if t_norm in normalized(d['title'])]
    matched_proj = [
        it for it in db.project_month_debts(target_m, include_overdue=False)
        if it.get('projected') and it.get('id') is None and t_norm in normalized(it['title'])
    ]
    matched_txs = [t for t in month_txs if t_norm in normalized(t['description']) or t_norm in normalized(t['category'])]
    if not matched_debts and not matched_proj and not matched_txs:
        return f'🔎 Nenhuma conta ou pagamento encontrado para *"{term_clean}"* em {m_br}.'
    lines = [f'🔎 *Status de "{term_clean}" em {m_br}:*\n']
    for d in matched_debts:
        rem = d['original_amount'] - d['paid_amount']
        if rem <= 0:
            dt_p = db.short_date(d['paid_at']) if d.get('paid_at') else db.short_date(d['due_date'])
            lines.append(f'✅ *PAGA* — #{d["id"]} {d["title"]} (`{db.brl(d["original_amount"])}`, paga em `{dt_p}`)')
        else:
            lines.append(f'⏳ *EM ABERTO* — #{d["id"]} {d["title"]} (falta `{db.brl(db.monthly_due_amount(d))}`, vence `{db.short_date(d["due_date"])}`)')
    for it in matched_proj:
        lines.append(f'⏳ *PREVISTA (FIXA)* — {it["title"]} (`{db.brl(it["monthly_due"])}`, vence `{db.short_date(it["due_date"])}`)')
    if not matched_debts and not matched_proj:
        for t in matched_txs[:5]:
            lines.append(f'✅ *PAGO* — #{t["id"]} {db.short_date(t["occurred_at"])} `{db.brl(t["amount"])}` | {t["category"]} — {t["description"]}')
    return '\n'.join(lines)


def execute_data_query(query_name, params=None):
    """Despacha consultas estruturadas (vindas do roteador de IA) direto para o SQLite.
    Retorna texto pronto formatado, ou None se os parâmetros forem insuficientes/inválidos."""
    p = params if isinstance(params, dict) else {}
    q = str(query_name or '').strip().lower()

    if q == 'bills_period':
        s_iso = _valid_iso_date(p.get('start_date'))
        e_iso = _valid_iso_date(p.get('end_date'))
        if s_iso and e_iso:
            return format_period_bills(s_iso, e_iso)
        return None

    if q == 'overdue_bills':
        return format_overdue_bills()

    if q == 'day_transactions':
        day_iso = _valid_iso_date(p.get('date') or p.get('start_date'))
        if not day_iso:
            return None
        return format_day_transactions(day_iso, kind=_valid_kind(p.get('kind')))

    if q == 'last_transaction':
        return format_last_transaction(kind=_valid_kind(p.get('kind')))

    if q == 'transactions_summary':
        s_iso = _valid_iso_date(p.get('start_date') or p.get('date'))
        e_iso = _valid_iso_date(p.get('end_date') or p.get('date') or s_iso)
        if not s_iso:
            m = _valid_month(p.get('month'))
            if m and m != 'all':
                import calendar
                yr, mo = (int(x) for x in m.split('-'))
                s_iso, e_iso = f'{m}-01', f'{m}-{calendar.monthrange(yr, mo)[1]:02d}'
            else:
                today = db.now().date().isoformat()
                s_iso = e_iso = today
        kind = _valid_kind(p.get('kind')) or 'despesa'
        term = str(p.get('term') or '').strip() or None
        return format_transactions_summary(s_iso, e_iso or s_iso, kind=kind, term=term)

    if q == 'bill_status':
        term = str(p.get('term') or p.get('title') or p.get('query') or '').strip()
        return format_bill_status(term, month=p.get('month')) if term else None

    if q == 'simulate_purchase':
        amt_raw = p.get('amount')
        if amt_raw in (None, ''):
            return None
        try:
            amt_cents = db.money_to_cents(amt_raw)
        except ValueError:
            return None
        inst = max(1, min(48, int(p.get('installments') or 1)))
        first_due = _valid_iso_date(p.get('first_due_date'))
        return format_simulation_result(db.simulate_purchase(amt_cents, installments=inst, first_due_iso=first_due))

    return None
