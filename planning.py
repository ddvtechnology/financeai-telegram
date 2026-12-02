"""Motor de planejamento financeiro cronológico, simulador de compras e contexto para IA.

Separado de db.py para manter a camada de persistência (SQLite/DBA) enxuta e isolada
da lógica de projeção mensal, fluxo dia a dia e análise de gastos variáveis.
"""
import calendar
import re
import unicodedata
from datetime import date, timedelta

import db


def _norm(text):
    return unicodedata.normalize('NFKD', str(text or '').lower()).encode('ascii', 'ignore').decode('ascii')


def _months_diff(m_start, m_end):
    y1, m1 = (int(x) for x in m_start.split('-'))
    y2, m2 = (int(x) for x in m_end.split('-'))
    return (y2 - y1) * 12 + (m2 - m1)


def month_spending_breakdown(month=None):
    """Separa ganhos e gastos reais do mês (contas pagas vs. gastos avulsos/variáveis)."""
    current = db.now().strftime('%Y-%m')
    month = month or current
    year, month_num = (int(x) for x in month.split('-'))
    days_in_month = calendar.monthrange(year, month_num)[1]
    elapsed_days = max(1, db.now().day) if month == current else days_in_month
    remaining_days = max(0, days_in_month - db.now().day) if month == current else days_in_month
    cutoff_30d = (db.now().date() - timedelta(days=29)).isoformat()

    with db.conn() as c:
        txs = [dict(r) for r in c.execute(
            'SELECT kind, amount, debt_id, occurred_at FROM transactions WHERE substr(occurred_at,1,7)=?',
            (month,),
        )]
        recent_var = c.execute(
            "SELECT COALESCE(SUM(amount), 0) AS total "
            "FROM transactions WHERE kind='despesa' AND debt_id IS NULL AND substr(occurred_at,1,10) >= ?",
            (cutoff_30d,),
        ).fetchone()
        first_tx_row = c.execute('SELECT MIN(substr(occurred_at,1,10)) AS d FROM transactions').fetchone()

    income_total = sum(t['amount'] for t in txs if t['kind'] == 'receita')
    debt_paid_total = sum(t['amount'] for t in txs if t['kind'] == 'despesa' and t['debt_id'])
    variable_expense_total = sum(t['amount'] for t in txs if t['kind'] == 'despesa' and not t['debt_id'])
    expense_total = debt_paid_total + variable_expense_total

    if first_tx_row and first_tx_row['d']:
        span_days = max(1, min(30, (db.now().date() - date.fromisoformat(first_tx_row['d'])).days + 1))
    else:
        span_days = elapsed_days
    recent_30d_var = int(recent_var['total']) if recent_var else 0
    daily_var_avg = round(variable_expense_total / elapsed_days) if variable_expense_total > 0 else round(recent_30d_var / span_days)
    monthly_var_pace = round(daily_var_avg * days_in_month)

    return {
        'month': month,
        'days_in_month': days_in_month,
        'elapsed_days': elapsed_days,
        'remaining_days': remaining_days,
        'income_total': income_total,
        'expense_total': expense_total,
        'debt_paid_total': debt_paid_total,
        'variable_expense_total': variable_expense_total,
        'recent_30d_variable_total': recent_30d_var,
        'daily_variable_avg': daily_var_avg,
        'monthly_variable_pace': monthly_var_pace,
    }


def fixed_income_status(month):
    """Verifica quais receitas fixas já entraram em `month` e quanto ainda falta receber
    (sem abater receitas extras avulsas e sem confundir parcelas diferentes do salário)."""
    incomes = db.get_fixed_incomes(active_only=True)
    expected = sum(i['amount'] for i in incomes)
    current = db.now().strftime('%Y-%m')

    if month < current:
        txs_past = [t for t in db.month_transactions(month) if t['kind'] == 'receita']
        total_past = sum(int(t['amount']) for t in txs_past)
        return {
            'expected': expected, 'received_fixed': expected, 'remaining_fixed': 0,
            'received_extra': max(0, total_past - expected), 'received_total': total_past,
            'items': [dict(i, received=True) for i in incomes],
        }
    if month > current:
        return {
            'expected': expected, 'received_fixed': 0, 'remaining_fixed': expected,
            'received_extra': 0, 'received_total': 0,
            'items': [dict(i, received=False) for i in incomes],
        }

    txs = [t for t in db.month_transactions(month) if t['kind'] == 'receita']
    used_tx_ids = set()
    matched_map = {}

    # Passada 1: valor exato
    for inc in incomes:
        inc_norm = _norm(inc['title'])
        candidates = [t for t in txs if t['id'] not in used_tx_ids and int(t['amount']) == inc['amount']]
        if candidates:
            chosen = next(
                (t for t in candidates if any(w in _norm(f"{t['category']} {t['description']}") for w in re.findall(r'[a-z0-9]{3,}', inc_norm))),
                candidates[0],
            )
            matched_map[inc['id']] = chosen
            used_tx_ids.add(chosen['id'])

    # Passada 2: aproximação estrita (<= 8% e <= R$ 50) respeitando dia 15 vs dia 30
    for inc in incomes:
        if inc['id'] in matched_map:
            continue
        inc_norm = _norm(inc['title'])
        inc_words = [w for w in re.findall(r'[a-z0-9]+', inc_norm) if len(w) >= 4 and w not in ('parcela', 'salario', 'renda', 'fixa')]
        tol = min(5000, max(1000, int(inc['amount'] * 0.08)))
        for t in txs:
            if t['id'] in used_tx_ids:
                continue
            if abs(int(t['amount']) - inc['amount']) > tol:
                continue
            t_norm = _norm(f"{t['category']} {t['description']}")
            if '15' in inc_norm and ('30' in t_norm or 'fim' in t_norm or 'complemento' in t_norm):
                continue
            if ('30' in inc_norm or 'fim' in inc_norm) and '15' in t_norm:
                continue
            if (inc_words and any(w in t_norm for w in inc_words)) or ('sal' in inc_norm and 'sal' in t_norm):
                matched_map[inc['id']] = t
                used_tx_ids.add(t['id'])
                break

    items = []
    received_fixed = 0
    for inc in incomes:
        is_rec = inc['id'] in matched_map
        if is_rec:
            received_fixed += inc['amount']
        items.append(dict(inc, received=is_rec))

    received_total = sum(int(t['amount']) for t in txs)
    received_extra = sum(int(t['amount']) for t in txs if t['id'] not in used_tx_ids)
    return {
        'expected': expected,
        'received_fixed': received_fixed,
        'remaining_fixed': max(0, expected - received_fixed),
        'received_extra': received_extra,
        'received_total': received_total,
        'items': items,
    }


def project_month_debts(target_m, include_overdue=None):
    """Retorna TUDO que há para pagar em `target_m` (fixas + parcelas + avulsas + tetos mensais),
    sem deixar nenhuma conta fixa de fora seja no mês atual ou em meses futuros."""
    current = db.now().strftime('%Y-%m')
    open_debts = db.get_debts(open_only=True)
    if include_overdue is None:
        include_overdue = (target_m == current)

    if include_overdue:
        actual = [d for d in open_debts if d['due_date'][:7] <= target_m]
    else:
        actual = [d for d in open_debts if d['due_date'][:7] == target_m]

    # Contas já existentes em `debts` para `target_m` (inclusive já pagas adiantado) para não duplicar fixas
    with db.conn() as c:
        existing_in_month = [dict(r) for r in c.execute(
            'SELECT id, title, due_date, recurring_id FROM debts WHERE substr(due_date, 1, 7) = ?',
            (target_m,),
        )]

    items = []
    for d in actual:
        items.append({
            'id': d['id'],
            'title': d['title'],
            'due_date': d['due_date'],
            'monthly_due': db.monthly_due_amount(d),
            'remaining': d['original_amount'] - d['paid_amount'],
            'recurring_id': d.get('recurring_id'),
            'projected': False,
        })

    if target_m >= current:
        year, month_num = (int(x) for x in target_m.split('-'))
        max_day = calendar.monthrange(year, month_num)[1]

        # 1) Contas fixas ativas ainda não materializadas em `debts` para `target_m`
        for r in db.get_recurring(active_only=True):
            if r.get('last_generated') and r['last_generated'] >= target_m:
                continue
            if r.get('weekday') is not None:
                today_dt = db.now().date()
                for d_num in range(1, max_day + 1):
                    dt = date(year, month_num, d_num)
                    if dt.weekday() != r['weekday']:
                        continue
                    if r.get('last_generated') is None and target_m == current and dt <= today_dt:
                        continue
                    due_iso = dt.isoformat()
                    already = any(
                        (e['recurring_id'] == r['id'] and e['due_date'] == due_iso)
                        or (e['title'] == r['title'] and e['due_date'] == due_iso)
                        for e in existing_in_month
                    )
                    if not already:
                        items.append({
                            'id': None, 'title': r['title'], 'due_date': due_iso,
                            'monthly_due': r['amount'], 'remaining': r['amount'],
                            'recurring_id': r['id'], 'projected': True,
                        })
            else:
                due_iso = f"{target_m}-{min(int(r['day']), max_day):02d}"
                already = any(
                    e['recurring_id'] == r['id'] or e['title'] == r['title']
                    for e in existing_in_month
                )
                if not already:
                    items.append({
                        'id': None, 'title': r['title'], 'due_date': due_iso,
                        'monthly_due': r['amount'], 'remaining': r['amount'],
                        'recurring_id': r['id'], 'projected': True,
                    })

        # 2) Contas com teto mensal configurável (`monthly_cap`) em mês anterior
        for d in open_debts:
            d_m = d['due_date'][:7]
            rem = d['original_amount'] - d['paid_amount']
            m_amt = db.monthly_due_amount(d)
            if m_amt < rem and d_m < target_m:
                k = _months_diff(d_m, target_m)
                rem_at_target = rem - k * m_amt
                if rem_at_target > 0 and not any(x['title'] == d['title'] for x in items):
                    amt_target = min(m_amt, rem_at_target)
                    due_iso = f"{target_m}-{min(int(d['due_date'][8:10]), max_day):02d}"
                    items.append({
                        'id': d['id'], 'title': d['title'], 'due_date': due_iso,
                        'monthly_due': amt_target, 'remaining': rem_at_target,
                        'recurring_id': d.get('recurring_id'), 'projected': True,
                    })

    items.sort(key=lambda x: (x['due_date'], x['title']))
    return items


def bills_in_period(start_iso, end_iso):
    """Retorna TODAS as contas a pagar (fixas + parcelas + avulsas + tetos mensais)
    unificadas dentro do intervalo [start_iso, end_iso] (AAAA-MM-DD, inclusive)."""
    s_dt = date.fromisoformat(str(start_iso)[:10])
    e_dt = date.fromisoformat(str(end_iso)[:10])
    if e_dt < s_dt:
        s_dt, e_dt = e_dt, s_dt
    start_s, end_s = s_dt.isoformat(), e_dt.isoformat()
    cur_m = db.now().strftime('%Y-%m')
    today_s = db.now().date().isoformat()

    m_iter = start_s[:7]
    end_m = end_s[:7]
    months = []
    while m_iter <= end_m and len(months) < 12:
        months.append(m_iter)
        m_iter = db.next_month(m_iter)

    items = []
    overdue_items = []
    seen_real_ids = set()
    seen_overdue_ids = set()
    for m in months:
        include_late = (m == cur_m and start_s <= today_s)
        for it in project_month_debts(m, include_overdue=include_late):
            if include_late and it['due_date'] < start_s and it['due_date'] < today_s:
                if it['id'] is not None:
                    if it['id'] in seen_overdue_ids:
                        continue
                    seen_overdue_ids.add(it['id'])
                overdue_items.append(it)
                continue
            if not (start_s <= it['due_date'] <= end_s):
                continue
            if it['id'] is not None and not it['projected']:
                if it['id'] in seen_real_ids:
                    continue
                seen_real_ids.add(it['id'])
            items.append(it)

    items.sort(key=lambda x: (x['due_date'], x['title']))
    overdue_items.sort(key=lambda x: (x['due_date'], x['title']))
    fixed_total = sum(x['monthly_due'] for x in items if x.get('recurring_id'))
    total = sum(x['monthly_due'] for x in items)
    overdue_total = sum(x['monthly_due'] for x in overdue_items)
    return {
        'start': start_s,
        'end': end_s,
        'items': items,
        'total': total,
        'fixed_total': fixed_total,
        'non_fixed_total': total - fixed_total,
        'overdue_items': overdue_items,
        'overdue_total': overdue_total,
        'total_with_overdue': total + overdue_total,
    }


def _simulate_month_cashflow(month, opening_balance, items, inc_info, extra_incomes=None, extra_outflows=None):
    """Simula o caixa dia a dia dentro de `month` para detectar qualquer vale/negativo antes das entradas."""
    current = db.now().strftime('%Y-%m')
    today_iso = db.now().date().isoformat()
    year, month_num = (int(x) for x in month.split('-'))
    max_day = calendar.monthrange(year, month_num)[1]
    by_day = {}

    def _add(ev_date, delta, kind, label):
        entry = by_day.setdefault(ev_date, {'in': 0, 'out': 0, 'events': []})
        entry[kind] += delta
        entry['events'].append((kind, delta, label))

    for x in items:
        is_late = (month == current and x['due_date'] < today_iso)
        eff_date = today_iso if is_late else x['due_date']
        lbl = f"{x['title']} (atrasada {db.short_date(x['due_date'])[:5]})" if is_late else x['title']
        _add(eff_date, x['monthly_due'], 'out', lbl)

    for inc in inc_info.get('items', []):
        if inc.get('received'):
            continue
        raw_dt = f"{month}-{min(int(inc['day']), max_day):02d}"
        eff_date = today_iso if (month == current and raw_dt < today_iso) else raw_dt
        _add(eff_date, inc['amount'], 'in', inc['title'])

    for exp in (extra_incomes or []):
        eff_date = today_iso if (month == current and exp['expected_date'] < today_iso) else exp['expected_date']
        _add(eff_date, exp['amount'], 'in', exp['title'])

    for out_dt, out_amt, out_lbl in (extra_outflows or []):
        if out_amt <= 0:
            continue
        eff_date = today_iso if (month == current and out_dt < today_iso) else out_dt
        _add(eff_date, out_amt, 'out', out_lbl)

    start_date = today_iso if month == current else f'{month}-01'
    bal = opening_balance
    min_balance = opening_balance
    min_balance_date = start_date
    day14_iso, day15_iso = f'{month}-14', f'{month}-15'
    before_day15_balance = opening_balance
    end_q1_balance = opening_balance
    timeline = []

    for d_iso in sorted(by_day):
        ev = by_day[d_iso]
        bal = bal + ev['in'] - ev['out']
        if bal < min_balance:
            min_balance, min_balance_date = bal, d_iso
        if d_iso <= day14_iso:
            before_day15_balance = bal
        if d_iso <= day15_iso:
            end_q1_balance = bal
        timeline.append({'date': d_iso, 'in': ev['in'], 'out': ev['out'], 'balance': bal, 'events': ev['events']})

    if not any(t['date'] <= day15_iso for t in timeline):
        end_q1_balance = before_day15_balance

    negative_days = [(t['date'], t['balance']) for t in timeline if t['balance'] < 0]
    return {
        'before_day15_balance': before_day15_balance,
        'end_q1_balance': end_q1_balance,
        'min_balance': min_balance,
        'min_balance_date': min_balance_date,
        'shortage': abs(min_balance) if min_balance < 0 else 0,
        'negative_days': negative_days,
        'closing_balance': bal,
        'timeline': timeline,
    }


def _budget_weekly_outflows(month, remaining_budget_cents):
    if remaining_budget_cents <= 0:
        return []
    current = db.now().strftime('%Y-%m')
    today_day = db.now().day
    year, month_num = (int(x) for x in month.split('-'))
    max_day = calendar.monthrange(year, month_num)[1]
    anchors = [d for d in (7, 14, 21, min(28, max_day)) if month != current or d >= today_day] or [min(max_day, today_day)]
    base, rem = divmod(remaining_budget_cents, len(anchors))
    return [
        (f'{month}-{d:02d}', base + (1 if i < rem else 0), 'Orçamento gastos avulsos')
        for i, d in enumerate(anchors)
        if base + (1 if i < rem else 0) > 0
    ]


def cumulative_planning(target_m=None, extra_outflows_by_month=None):
    """Calcula o fluxo cronológico em cascata desde o 1º mês ativo até `target_m` + lookahead do mês seguinte."""
    current = db.now().strftime('%Y-%m')
    s = db.summary(current)
    open_debts = db.get_debts(open_only=True)
    debt_months = db.get_debt_months()
    all_expected = db.get_expected_incomes(pending_only=True)
    cur_inc = fixed_income_status(current)
    has_current_pending = (
        any(d['due_date'][:7] <= current for d in open_debts)
        or cur_inc['remaining_fixed'] > 0
        or any(e['expected_date'][:7] <= current for e in all_expected)
        or bool((extra_outflows_by_month or {}).get(current))
    )
    start_m = current if has_current_pending else (debt_months[0] if debt_months else current)
    target_m = target_m or start_m

    lookahead_m = db.next_month(target_m) if target_m >= start_m else target_m
    seq = [start_m]
    cur_iter = start_m
    while cur_iter < lookahead_m and len(seq) < 36:
        cur_iter = db.next_month(cur_iter)
        seq.append(cur_iter)
    if target_m < start_m:
        seq = [target_m]

    running_balance = s['total']
    running_prudent = s['total']
    var_budget = db.get_variable_budget()
    breakdown_current = month_spending_breakdown(current)
    step_data = {}

    for m in seq:
        opening, opening_prudent = running_balance, running_prudent
        inc_info = fixed_income_status(m)
        items = project_month_debts(m)
        exp_items = [e for e in all_expected if (e['expected_date'][:7] <= m if m == current else e['expected_date'][:7] == m)]
        exp_total = sum(e['amount'] for e in exp_items)

        overdue_items = [x for x in items if x['due_date'][:7] < m]
        q1_items = [x for x in items if x['due_date'][:7] == m and int(x['due_date'][8:10]) <= 15]
        q2_items = [x for x in items if x['due_date'][:7] == m and int(x['due_date'][8:10]) > 15]
        overdue_total = sum(x['monthly_due'] for x in overdue_items)
        q1_total = sum(x['monthly_due'] for x in q1_items)
        q2_total = sum(x['monthly_due'] for x in q2_items)
        registered_total = sum(x['monthly_due'] for x in items if not x['projected'])
        projected_fixed_total = sum(x['monthly_due'] for x in items if x['projected'])
        flow_total = overdue_total + q1_total + q2_total

        sim_extra_outs = list((extra_outflows_by_month or {}).get(m, []))
        sim = _simulate_month_cashflow(m, opening, items, inc_info, extra_incomes=exp_items, extra_outflows=sim_extra_outs)
        closing = sim['closing_balance']

        prudent_sim = None
        var_rem_m = 0
        if var_budget > 0:
            var_rem_m = max(0, var_budget - breakdown_current['variable_expense_total']) if m == current else var_budget
            prudent_sim = _simulate_month_cashflow(
                m, opening_prudent, items, inc_info,
                extra_incomes=exp_items,
                extra_outflows=sim_extra_outs + _budget_weekly_outflows(m, var_rem_m),
            )
            running_prudent = prudent_sim['closing_balance']
        else:
            running_prudent = closing

        step_data[m] = {
            'month': m, 'start_m': start_m, 'opening_balance': opening,
            'income_info': inc_info, 'expected_extra_items': exp_items, 'expected_extra_total': exp_total,
            'items': items, 'overdue_items': overdue_items, 'overdue_total': overdue_total,
            'q1_items': q1_items, 'q2_items': q2_items,
            'q1_total': q1_total, 'q2_total': q2_total,
            'registered_total': registered_total, 'projected_fixed_total': projected_fixed_total,
            'flow_total': flow_total, 'closing_balance': closing,
            'before_day15_balance': sim['before_day15_balance'],
            'end_q1_balance': sim['end_q1_balance'],
            'min_balance': sim['min_balance'], 'min_balance_date': sim['min_balance_date'],
            'shortage': sim['shortage'], 'negative_days': sim['negative_days'],
            'timeline': sim['timeline'], 'breakdown': breakdown_current,
            'variable_budget': var_budget, 'variable_budget_remaining': var_rem_m,
            'prudent_min_balance': prudent_sim['min_balance'] if prudent_sim else None,
            'prudent_min_date': prudent_sim['min_balance_date'] if prudent_sim else None,
            'prudent_closing_balance': prudent_sim['closing_balance'] if prudent_sim else None,
            'prudent_shortage': prudent_sim['shortage'] if prudent_sim else 0,
        }
        running_balance = closing

    res = step_data[target_m]
    nxt = step_data.get(db.next_month(target_m))
    res.update({
        'next_month': nxt['month'] if nxt else None,
        'next_month_min_balance': nxt['min_balance'] if nxt else None,
        'next_month_min_date': nxt['min_balance_date'] if nxt else None,
        'next_month_shortage': nxt['shortage'] if nxt else 0,
        'next_month_q1_total': nxt['q1_total'] if nxt else 0,
        'next_month_before_day15': nxt['before_day15_balance'] if nxt else None,
    })
    return res


def planning():
    current = db.now().strftime('%Y-%m')
    s = db.summary(current)
    next_m = db.next_month(current)
    due = sum(x['monthly_due'] for x in project_month_debts(current))
    following = sum(x['monthly_due'] for x in project_month_debts(next_m))
    return {
        'month': current, 'balance': s['total'], 'income_month': s['receita'], 'spent_month': s['despesa'],
        'due_remaining_month': due, 'due_next_month': following,
    }


def simulate_purchase(total_cents, installments=1, first_due_iso=None):
    """Simula sem alterar o banco o impacto cronológico de uma compra à vista ou parcelada."""
    if int(total_cents) <= 0:
        raise ValueError('Valor inválido para simulação.')
    count = max(1, min(48, int(installments or 1)))
    first_dt = first_due_iso or db.now().date().isoformat()
    date.fromisoformat(first_dt)

    base_val, rem = divmod(int(total_cents), count)
    extra_by_m, parts = {}, []
    cur_dt = first_dt
    for idx in range(1, count + 1):
        amt = base_val + (1 if idx <= rem else 0)
        lbl = f'Simulação [{idx}/{count}]' if count > 1 else 'Simulação à vista'
        extra_by_m.setdefault(cur_dt[:7], []).append((cur_dt, amt, lbl))
        parts.append((cur_dt, amt))
        cur_dt = db._next_month_due(cur_dt)

    current = db.now().strftime('%Y-%m')
    months_to_check = [current]
    it = current
    for _ in range(3):
        it = db.next_month(it)
        months_to_check.append(it)
    months_to_check = sorted(set(months_to_check) | set(extra_by_m))[:4]

    report_months = []
    any_negative = worsens_shortage = False
    for m in months_to_check:
        before = cumulative_planning(m)
        after = cumulative_planning(m, extra_outflows_by_month=extra_by_m)
        any_negative = any_negative or after['shortage'] > 0
        worsens_shortage = worsens_shortage or after['shortage'] > before['shortage']
        report_months.append({
            'month': m,
            'before_min': before['min_balance'], 'after_min': after['min_balance'],
            'after_min_date': after['min_balance_date'],
            'before_closing': before['closing_balance'], 'after_closing': after['closing_balance'],
            'before_shortage': before['shortage'], 'after_shortage': after['shortage'],
        })

    return {
        'total_cents': int(total_cents), 'installments': count, 'parts': parts,
        'safe': not any_negative, 'worsens_shortage': worsens_shortage, 'months': report_months,
    }


def _bill_ends_in_month(item, target_m):
    """Retorna True se a conta não-fixa encerra/quita definitivamente em `target_m`."""
    if item.get('recurring_id') or item['due_date'][:7] != target_m:
        return False
    if item['monthly_due'] < item['remaining']:
        return False
    m_inst = re.search(r'\[(\d+)\s*/\s*(\d+)\]', str(item.get('title') or ''))
    if m_inst:
        return int(m_inst.group(1)) >= int(m_inst.group(2))
    return True


def ai_context():
    """Contexto financeiro enxuto e 100% fiel ao banco para o modelo de IA."""
    s = db.summary()
    debts = db.get_debts(open_only=True)
    tx = db.get_transactions(50)
    bd = month_spending_breakdown(s['month'])
    fixed_incomes = db.get_fixed_incomes(active_only=True)
    with db.conn() as c:
        last_inc = c.execute("SELECT * FROM transactions WHERE kind='receita' ORDER BY substr(occurred_at,1,10) DESC, id DESC LIMIT 1").fetchone()
        last_exp = c.execute("SELECT * FROM transactions WHERE kind='despesa' ORDER BY substr(occurred_at,1,10) DESC, id DESC LIMIT 1").fetchone()
        paid_month_debts = [dict(r) for r in c.execute(
            '''SELECT d.id, d.title, d.due_date, d.original_amount, MAX(dp.paid_at) AS paid_at
               FROM debts d LEFT JOIN debt_payments dp ON dp.debt_id = d.id
               WHERE d.paid_amount >= d.original_amount
                 AND (substr(d.due_date, 1, 7) = ? OR substr(dp.paid_at, 1, 7) = ?)
               GROUP BY d.id ORDER BY d.due_date, d.id''',
            (s['month'], s['month']),
        )]

    profile = db.get_profile()
    lines = [
        f"Mês atual: {s['month']}",
        f"Receitas registradas no mês: {db.brl(s['receita'])}",
        f"Despesas registradas no mês: {db.brl(s['despesa'])} (Contas/dívidas pagas: {db.brl(bd['debt_paid_total'])} | Gastos avulsos/variáveis: {db.brl(bd['variable_expense_total'])})",
        f"Ritmo médio atual de gastos avulsos/variáveis: {db.brl(bd['daily_variable_avg'])}/dia (~{db.brl(bd['monthly_variable_pace'])}/mês)",
        f"Saldo histórico registrado (caixa real de hoje): {db.brl(s['total'])}",
        ("Última receita real registrada no banco: "
         f"#{last_inc['id']} {db.short_date(last_inc['occurred_at'])} | {db.brl(last_inc['amount'])} | {last_inc['category']} — {last_inc['description']}"
         if last_inc else 'Última receita real registrada no banco: Nenhuma'),
        ("Última despesa real registrada no banco: "
         f"#{last_exp['id']} {db.short_date(last_exp['occurred_at'])} | {db.brl(last_exp['amount'])} | {last_exp['category']} — {last_exp['description']}"
         if last_exp else 'Última despesa real registrada no banco: Nenhuma'),
    ]

    if fixed_incomes:
        lines.append('\nReceitas fixas cadastradas no app (FONTE PRINCIPAL):')
        for inc in fixed_incomes:
            lines.append(f"- Dia {inc['day']:02d}: {inc['title']} — {db.brl(inc['amount'])} ({inc['category']})")
        lines.append(f"  Total de receitas fixas mensais: {db.brl(sum(i['amount'] for i in fixed_incomes))}")

    pending_exp = db.get_expected_incomes(pending_only=True)
    if pending_exp:
        lines.append('\nReceitas futuras pontuais a receber:')
        for e in pending_exp:
            lines.append(f"- #{e['id']} {e['title']}: {db.brl(e['amount'])} (previsto {db.short_date(e['expected_date'])})")

    var_budget = db.get_variable_budget()
    if var_budget > 0:
        lines.append(f"Orçamento mensal definido para gastos avulsos/variáveis: {db.brl(var_budget)}/mês")

    if profile:
        lines.append('\n=== PERFIL FINANCEIRO DO USUÁRIO ===')
        for key, label in (('renda_fixa', 'RENDA FIXA (PERFIL):'), ('renda_mensal_esperada', 'Renda mensal esperada: R$ '),
                           ('renda_unica', 'RECEITAS ÚNICAS:'), ('previsao_meses', 'PREVISÃO DE RECEITAS:'),
                           ('meta_poupanca_mensal', 'Meta de poupança mensal: R$ '), ('observacoes_planejamento', 'Observações: ')):
            if key in profile:
                lines.append(f'{label}\n{profile[key]}' if label.endswith(':') else f'{label}{profile[key]}')
        lines.append('=== FIM DO PERFIL ===')

    recurring = db.get_recurring()
    if recurring:
        w_names = ('segunda-feira', 'terça-feira', 'quarta-feira', 'quinta-feira', 'sexta-feira', 'sábado', 'domingo')
        lines.append('\nContas fixas cadastradas (VALORES ATUAIS REAIS — prevalecem sobre observações antigas):')
        for r in recurring:
            when_str = f"toda {w_names[r['weekday']]}" if r.get('weekday') is not None else f"todo dia {r['day']:02d}"
            lines.append(f"- #{r['id']} {r['title']}: {db.brl(r['amount'])} ({when_str})")

    if paid_month_debts:
        lines.append(f"\nContas/dívidas JÁ QUITADAS referentes a {s['month'][5:]}/{s['month'][:4]} (NÃO estão atrasadas):")
        for pd in paid_month_debts:
            paid_info = f"paga em {db.short_date(pd['paid_at'])}" if pd.get('paid_at') else 'quitada'
            lines.append(f"- #{pd['id']} {pd['title']}: {db.brl(pd['original_amount'])} (vencia {db.short_date(pd['due_date'])}, {paid_info})")

    today_dt = db.now().date()
    today_iso = today_dt.isoformat()
    overdue_open = [d for d in debts if d['due_date'] < today_iso]
    lines.append(f"\n=== CONTAS ATRASADAS EM ABERTO (VENCIDAS ANTES DE {db.short_date(today_iso)}) ===")
    if overdue_open:
        for od in overdue_open:
            days_late = (today_dt - date.fromisoformat(od['due_date'])).days
            kind_tag = '[fixa]' if od.get('recurring_id') else '[parcela/avulsa]'
            lines.append(
                f"- #{od['id']} {od['title']} {kind_tag}: {db.brl(db.monthly_due_amount(od))} "
                f"(venceu {db.short_date(od['due_date'])} — {days_late} dia(s) de atraso)"
            )
        lines.append(f"Total atrasado em aberto: {db.brl(sum(db.monthly_due_amount(d) for d in overdue_open))} ({len(overdue_open)} conta(s))")
    else:
        lines.append('- Nenhuma conta atrasada em aberto.')

    future_debt_months = [m for m in db.get_debt_months() if m >= s['month']]
    proj_months = sorted({s['month'], db.next_month(s['month']), db.next_month(db.next_month(s['month']))} | set(future_debt_months[:4]))[:3]
    lines.append('\n=== AGENDA UNIFICADA DE CONTAS A PAGAR POR MÊS (FIXAS + PARCELAS + AVULSAS JUNTAS) ===')
    any_bill = False
    for m_proj in proj_months:
        m_items = project_month_debts(m_proj, include_overdue=(m_proj == s['month']))
        m_lbl = f"{m_proj[5:]}/{m_proj[:4]}"
        if not m_items:
            lines.append(f"  [Mês {m_lbl}]: Nenhuma conta em aberto")
            continue
        any_bill = True
        late_tot = sum(x['monthly_due'] for x in m_items if x['due_date'][:7] < m_proj)
        q1_tot = sum(x['monthly_due'] for x in m_items if x['due_date'][:7] == m_proj and int(x['due_date'][8:10]) <= 15)
        q2_tot = sum(x['monthly_due'] for x in m_items if x['due_date'][:7] == m_proj and int(x['due_date'][8:10]) > 15)
        inc_m = fixed_income_status(m_proj)
        exp_m = db.get_expected_incomes(pending_only=True, month=m_proj)
        in_q1 = (
            sum(i['amount'] for i in inc_m['items'] if not i.get('received') and int(i['day']) <= 15)
            + sum(e['amount'] for e in exp_m if int(e['expected_date'][8:10]) <= 15)
        )
        in_q2 = (
            sum(i['amount'] for i in inc_m['items'] if not i.get('received') and int(i['day']) > 15)
            + sum(e['amount'] for e in exp_m if int(e['expected_date'][8:10]) > 15)
        )
        ending_items = [x for x in m_items if _bill_ends_in_month(x, m_proj)]
        ending_tot = sum(x['monthly_due'] for x in ending_items)
        late_part = f" | Atrasadas anteriores: {db.brl(late_tot)} (1ª quinzena + atrasadas: {db.brl(q1_tot + late_tot)})" if late_tot else ''
        end_part = f" | Encerram neste mês: {db.brl(ending_tot)} ({len(ending_items)} conta(s))" if ending_items else ''
        lines.append(
            f"  [Mês {m_lbl} — Total a pagar: {db.brl(late_tot + q1_tot + q2_tot)}{late_part} | "
            f"1ª quinzena (01-15): {db.brl(q1_tot)} | 2ª quinzena (16-31): {db.brl(q2_tot)}{end_part} | "
            f"Entradas a receber até dia 15: {db.brl(in_q1)} | dias 16-31: {db.brl(in_q2)}]:"
        )
        for x in m_items:
            kind_tag = '[fixa]' if x.get('recurring_id') else '[parcela/avulsa]'
            late_tag = ' [ATRASADA!]' if x['due_date'] < today_iso else ''
            end_tag = ' [ENCERRA NESTE MÊS]' if _bill_ends_in_month(x, m_proj) else ''
            id_txt = f"#{x['id']} " if x['id'] is not None else ''
            if x['monthly_due'] < x['remaining']:
                lines.append(f"  - {db.short_date(x['due_date'])} | {id_txt}{x['title']} {kind_tag}{late_tag}: {db.brl(x['monthly_due'])} no mês (saldo total {db.brl(x['remaining'])})")
            else:
                lines.append(f"  - {db.short_date(x['due_date'])} | {id_txt}{x['title']} {kind_tag}{late_tag}{end_tag}: {db.brl(x['monthly_due'])}")
    if not any_bill and not debts:
        lines.append('- Nenhuma conta cadastrada')

    lines.append('\n=== PROJEÇÃO CRONOLÓGICA OFICIAL POR MÊS (USE ESTES NÚMEROS EXATOS) ===')
    timeline_months = []
    for idx_m, m_proj in enumerate(proj_months):
        cp = cumulative_planning(m_proj)
        m_lbl = f"{m_proj[5:]}/{m_proj[:4]}"
        if cp['shortage'] > 0:
            neg_list = ', '.join(f"{db.short_date(dt)[:5]} ({db.brl(b)})" for dt, b in cp['negative_days'][:4])
            risk_note = f" | ALERTA CAIXA NEGATIVO NO MEIO DO MÊS: {neg_list} (pior ponto: {db.brl(cp['min_balance'])} em {db.short_date(cp['min_balance_date'])})"
        else:
            risk_note = f" | Menor saldo no mês: {db.brl(cp['min_balance'])} em {db.short_date(cp['min_balance_date'])}"
        lines.append(
            f"- Mês {m_lbl}: Saldo inicial {db.brl(cp['opening_balance'])} + "
            f"Entradas a receber {db.brl(cp['income_info']['remaining_fixed'] + cp['expected_extra_total'])} - "
            f"Total a pagar (fixas + parcelas) {db.brl(cp['flow_total'])} "
            f"= Saldo final comprometido: {db.brl(cp['closing_balance'])} "
            f"| Antes do dia 15: {db.brl(cp['before_day15_balance'])}{risk_note}"
        )
        if idx_m < 2 and cp['timeline']:
            timeline_months.append((m_lbl, cp))

    if timeline_months:
        lines.append('\n=== FLUXO DE CAIXA DIA A DIA (PERÍODOS ANTES E DEPOIS DAS ENTRADAS) ===')
        for m_lbl, cp in timeline_months:
            lines.append(f"  [{m_lbl} — Saldo inicial: {db.brl(cp['opening_balance'])}]:")
            for ev in cp['timeline']:
                parts_ev = [f"{'+' if k == 'in' else '-'}{db.brl(a)} {lbl[:36]}" for k, a, lbl in ev['events']]
                flag = ' [NEGATIVO!]' if ev['balance'] < 0 else (' [MENOR SALDO]' if ev['date'] == cp['min_balance_date'] else '')
                lines.append(f"  • {db.short_date(ev['date'])[:5]}: {', '.join(parts_ev)} => saldo {db.brl(ev['balance'])}{flag}")

    lines.append('\nMovimentações recentes (mais novas primeiro):')
    lines += [f"- #{t['id']} {db.short_date(t['occurred_at'])} | {t['kind']}: {db.brl(t['amount'])}, {t['category']}, {t['description'][:60]}" for t in tx] or ['- Nenhuma cadastrada']
    return '\n'.join(lines)
