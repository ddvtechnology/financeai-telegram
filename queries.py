"""Consultas determinísticas em linguagem natural (respostas diretas do SQLite, sem IA)."""
import calendar
import re
import unicodedata
from datetime import timedelta

import db


def normalized(text):
    text = unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode('ascii')
    return re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()


def looks_financial(text):
    plain = normalized(text)
    return bool(
        re.search(
            r'\b(gastei|gasto|despesa|comprei|paguei|pagamento|quitei|recebi|ganhei|salario|renda|receita|'
            r'conta a pagar|contas a pagar|vencimento|vence|divida|dividas|saldo|relatorio|historico|'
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


_MONTH_NAMES = {
    'janeiro': 1, 'jan': 1, 'fevereiro': 2, 'fev': 2, 'marco': 3, 'mar': 3,
    'abril': 4, 'abr': 4, 'maio': 5, 'mai': 5, 'junho': 6, 'jun': 6,
    'julho': 7, 'jul': 7, 'agosto': 8, 'ago': 8, 'setembro': 9, 'set': 9,
    'outubro': 10, 'out': 10, 'novembro': 11, 'nov': 11, 'dezembro': 12, 'dez': 12,
}


def extract_target_month(text):
    """Extrai o mês alvo ('AAAA-MM' ou 'all') mencionado em português, ou None se não especificado."""
    raw = str(text or '').strip()
    plain = normalized(raw)
    cur_dt = db.now().date()
    cur_m = cur_dt.strftime('%Y-%m')

    if re.search(r'\b(todos os meses|todas as contas|de todos meses)\b', plain):
        return 'all'
    if re.search(r'\b(proximo mes|mes que vem|mes seguinte)\b', plain):
        return db.next_month(cur_m)
    if re.search(r'\b(este mes|esse mes|neste mes|nesse mes|mes atual|desse mes|deste mes)\b', plain):
        return cur_m

    m_iso = re.search(r'\b(20\d{2})-(0[1-9]|1[0-2])\b', raw)
    if m_iso:
        return f'{m_iso.group(1)}-{m_iso.group(2)}'
    m_br = re.search(r'\b(0?[1-9]|1[0-2])/(20\d{2})\b', raw)
    if m_br:
        return f'{m_br.group(2)}-{int(m_br.group(1)):02d}'

    for name, num in _MONTH_NAMES.items():
        if re.search(rf'\b{name}\b', plain):
            m_yr = re.search(r'\b(20\d{2})\b', plain)
            year = int(m_yr.group(1)) if m_yr else (cur_dt.year + 1 if num < cur_dt.month else cur_dt.year)
            return f'{year}-{num:02d}'
    return None


def extract_date_period(text):
    """Extrai (start_iso, end_iso, label) quando a frase especifica um subperíodo
    (ex.: '01/12 a 15/12', 'primeira quinzena de dezembro', 'até dia 14 de dezembro', 'próximos 10 dias')."""
    raw = str(text or '').strip()
    plain = normalized(raw)
    today = db.now().date()
    cur_m = today.strftime('%Y-%m')

    def _resolve_dm(d_s, m_s, y_s):
        d_i, m_i = int(d_s), int(m_s)
        y_i = int(y_s) if y_s else (today.year + 1 if m_i < today.month else today.year)
        return db.parse_date(f'{d_i:02d}/{m_i:02d}/{y_i}')

    # 1. Intervalo explícito DD/MM a DD/MM (ou entre DD/MM e DD/MM)
    m_rng = re.search(
        r'\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\s*(?:a|ate|até|e|-|–)\s*(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b',
        raw, re.I,
    )
    if m_rng:
        try:
            s_iso = _resolve_dm(m_rng.group(1), m_rng.group(2), m_rng.group(3))
            e_iso = _resolve_dm(m_rng.group(4), m_rng.group(5), m_rng.group(6))
            return s_iso, e_iso, f'{db.short_date(s_iso)} a {db.short_date(e_iso)}'
        except ValueError:
            pass

    # 2. Próximos N dias / essa semana
    m_next = re.search(r'\bproximos?\s+(\d{1,2})\s+dias?\b', plain)
    if m_next:
        days = max(1, min(90, int(m_next.group(1))))
        e_dt = today + timedelta(days=days)
        return today.isoformat(), e_dt.isoformat(), f'próximos {days} dias ({db.short_date(today.isoformat())} a {db.short_date(e_dt.isoformat())})'
    if re.search(r'\b(essa semana|esta semana|nesta semana|nessa semana)\b', plain):
        e_dt = today + timedelta(days=7)
        return today.isoformat(), e_dt.isoformat(), f'próximos 7 dias ({db.short_date(today.isoformat())} a {db.short_date(e_dt.isoformat())})'

    # 3. Subperíodo dentro de um mês (quinzena, "dia X a Y", "até dia X", "antes do dia X")
    target_m = extract_target_month(raw)
    if target_m == 'all':
        return None
    m_use = target_m or cur_m
    yr, mo = (int(x) for x in m_use.split('-'))
    max_d = calendar.monthrange(yr, mo)[1]
    m_br = f'{mo:02d}/{yr}'

    if re.search(r'\b(1a|1|primeira)\s+quinzena\b', plain):
        return f'{m_use}-01', f'{m_use}-15', f'1ª quinzena de {m_br} (01 a 15)'
    if re.search(r'\b(2a|2|segunda)\s+quinzena\b', plain):
        return f'{m_use}-16', f'{m_use}-{max_d:02d}', f'2ª quinzena de {m_br} (16 a {max_d:02d})'

    m_dr = re.search(r'\b(?:do\s+dia|entre\s+(?:o\s+)?dia|dias?)\s+(\d{1,2})\s+(?:ao\s+dia|ao|a|ate|e)\s+(?:dia\s+)?(\d{1,2})\b', plain)
    if m_dr:
        d1, d2 = max(1, min(max_d, int(m_dr.group(1)))), max(1, min(max_d, int(m_dr.group(2))))
        if d1 <= d2:
            return f'{m_use}-{d1:02d}', f'{m_use}-{d2:02d}', f'dias {d1:02d} a {d2:02d} de {m_br}'

    m_before = re.search(r'\bantes\s+do\s+dia\s+(\d{1,2})\b', plain)
    if m_before:
        d_end = max(1, min(max_d, int(m_before.group(1)) - 1))
        return f'{m_use}-01', f'{m_use}-{d_end:02d}', f'antes do dia {int(m_before.group(1)):02d} de {m_br} (01 a {d_end:02d})'

    m_until = re.search(r'\bate\s+(?:o\s+)?dia\s+(\d{1,2})\b', plain)
    if m_until:
        d_end = max(1, min(max_d, int(m_until.group(1))))
        return f'{m_use}-01', f'{m_use}-{d_end:02d}', f'até dia {d_end:02d} de {m_br} (01 a {d_end:02d})'

    return None


def format_period_bills(start_iso, end_iso, label=None):
    """Formata TODAS as contas a pagar (fixas + parcelas/avulsas juntas) de um período específico."""
    cur_m = db.now().strftime('%Y-%m')
    next_m = db.next_month(cur_m)
    db.ensure_month_debts(cur_m)
    if start_iso[:7] <= next_m <= end_iso[:7]:
        db.ensure_month_debts(next_m)

    res = db.bills_in_period(start_iso, end_iso)
    lbl = label or f'{db.short_date(res["start"])} a {db.short_date(res["end"])}'
    items = res['items']
    if not items:
        return f'📅 *CONTAS A PAGAR ({lbl}):*\n\n🎉 Nenhuma conta (fixa ou avulsa) vencendo nesse período.'

    lines = [f'📅 *CONTAS A PAGAR ({lbl}) — fixas + parcelas:*\n']
    for it in items:
        is_fixed = bool(it.get('recurring_id'))
        badge = '🔁' if is_fixed else '📌'
        tag = ' _(fixa prevista)_' if (it['projected'] and it['id'] is None) else (f' *#{it["id"]}*' if it['id'] else '')
        due_br = db.short_date(it['due_date'])[:5]
        if it['monthly_due'] < it['remaining']:
            lines.append(f'{badge}{tag} *{it["title"]}* — `{db.brl(it["monthly_due"])}` _(saldo {db.brl(it["remaining"])})_ | 🗓 `{due_br}`')
        else:
            lines.append(f'{badge}{tag} *{it["title"]}* — `{db.brl(it["monthly_due"])}` | 🗓 `{due_br}`')

    lines.append('')
    lines.append(f'📆 *Total no período:* `{db.brl(res["total"])}` ({len(items)} conta(s))')
    if res['fixed_total'] and res['non_fixed_total']:
        lines.append(f'  ↳ Fixas: `{db.brl(res["fixed_total"])}` | Parcelas/avulsas: `{db.brl(res["non_fixed_total"])}`')
    return '\n'.join(lines)


def asks_debts(text):
    """Detecta pedidos diretos de listagem/busca de contas a pagar (sem confundir com cadastro, pagamento,
    receita ou pedidos analíticos que devem ir para a IA). Retorna (True, month_or_None) ou (False, None)."""
    raw = str(text or '').strip()
    plain = normalized(raw)
    if len(plain) > 120:
        return False, None
    if re.search(r'r\$|\b\d+[,.]\d{2}\b|\breais\b', raw, re.I):
        return False, None
    if re.search(
        r'\b(receb\w*|salario|ganh\w*|renda|paguei|quitei|ja\s+foi\s+pag|ja\s+pag|lembr\w*|'
        r'cadastr\w*|adicion\w*|parcelar|simular|posso|analis\w*|planej\w*|sobra\w*|'
        r'vai\s+faltar|negativo|consigo\s+pagar|da\s+pra\s+pagar|estrateg\w*)\b',
        plain,
    ):
        return False, None
    if re.search(
        r'\b(contas?\s+a\s+pagar|(?:o\s+que|oq|quanto)\s+(?:eu\s+)?(?:tenho|falta|ha)\s+(?:pra|para|a)\s+pagar|'
        r'quais\s+(?:sao\s+)?(?:as\s+|minhas\s+)?(?:contas|dividas)|'
        r'(?:ver|mostrar|mostra|buscar|listar|lista)\s+(?:as\s+|minhas\s+)?(?:contas|dividas)|'
        r'contas\s+(?:em\s+aberto|pendentes|de\s+\w+|do\s+\w+|desse|deste|para\s+pagar|ate|entre|na|no|nos))\b',
        plain,
    ):
        return True, extract_target_month(raw)
    return False, None


def asks_history(text):
    plain = normalized(text)
    m = re.fullmatch(
        r'(?:quais (?:sao|foram) )?(?:as |os |meus |minhas )*(?:ultimas?|ultimos?|recentes?) (?:\w+ )?'
        r'(despesas?|gastos?|receitas?|entradas?|movimentacoes|lancamentos|transacoes)'
        r'(?: registrad[oa]s?| recentes?)?(?: com (?:as )?datas?)?',
        plain,
    )
    if not m:
        return None
    word = m.group(1)
    if word.startswith(('despesa', 'gasto')):
        return 'despesa'
    if word.startswith(('receita', 'entrada')):
        return 'receita'
    return 'todas'


def parse_simulation_request(text):
    """Extrai (amount_cents, installments, first_due_iso) de frases como
    'Posso gastar 150 hoje?' ou 'Posso parcelar 300 em 3x dia 20?'."""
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


def format_day_transactions(day_iso, kind=None):
    rows = db.get_transactions_by_date(day_iso, kind=kind)
    day_br = db.short_date(day_iso)
    if not rows:
        lbl = 'pagamentos/despesas' if kind == 'despesa' else ('receitas' if kind == 'receita' else 'movimentações')
        return f'📅 *{day_br}*: nenhuma {lbl} registrada no banco nessa data.'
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


def direct_db_answer(text, bot_data=None):
    """Responde consultas frequentes direto pelo SQLite (zero alucinação, zero latência de IA)."""
    raw = str(text or '').strip()
    plain = normalized(raw)
    if len(plain) > 120:
        return None

    # 1. Última receita / última despesa / último lançamento
    m_last = re.fullmatch(
        r'(?:qual (?:foi |e )?(?:a |o )?(?:minha |meu )?)?(?:ultima|ultimo)\s+'
        r'(receita|receira|entrada|despesa|gasto|lancamento|movimentacao|transacao)(?:\s+registrad[oa])?',
        plain,
    )
    if m_last:
        w = m_last.group(1)
        kind = 'receita' if w in ('receita', 'receira', 'entrada') else ('despesa' if w in ('despesa', 'gasto') else None)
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

    # 2. Quanto gastei / recebi hoje, ontem ou este mês (com filtro opcional)
    m_sum = re.fullmatch(
        r'quanto\s+(?:eu\s+)?(gastei|paguei|recebi|ganhei)\s+'
        r'(?:com\s+(.+?)\s+)?(hoje|ontem|este mes|esse mes|neste mes|nesse mes|no mes)',
        plain,
    )
    if m_sum:
        verb, term, period = m_sum.group(1), m_sum.group(2), m_sum.group(3)
    else:
        m_sum = re.fullmatch(
            r'quanto\s+(?:eu\s+)?(gastei|paguei|recebi|ganhei)\s+'
            r'(hoje|ontem|este mes|esse mes|neste mes|nesse mes|no mes)(?:\s+com\s+(.+))?',
            plain,
        )
        verb, period, term = (m_sum.group(1), m_sum.group(2), m_sum.group(3)) if m_sum else (None, None, None)

    if verb and period:
        kind = 'receita' if verb in ('recebi', 'ganhei') else 'despesa'
        today = db.now().date()
        if period == 'hoje':
            prefix, p_label = today.isoformat(), f'hoje ({db.short_date(today.isoformat())})'
        elif period == 'ontem':
            yest = (today - timedelta(days=1)).isoformat()
            prefix, p_label = yest, f'ontem ({db.short_date(yest)})'
        else:
            prefix = today.strftime('%Y-%m')
            p_label = f'em {prefix[5:]}/{prefix[:4]}'
        with db.conn() as c:
            rows = c.execute(
                'SELECT amount, category, description FROM transactions WHERE kind=? AND occurred_at LIKE ?',
                (kind, prefix + '%'),
            ).fetchall()
        if term:
            t_norm = normalized(term)
            rows = [r for r in rows if t_norm in normalized(r['category']) or t_norm in normalized(r['description'])]
        verb_lbl = 'recebeu' if kind == 'receita' else 'gastou'
        term_lbl = f' com *{term.strip()}*' if term else ''
        return f'📊 Você {verb_lbl}{term_lbl} {p_label}: `{db.brl(sum(int(r["amount"]) for r in rows))}` ({len(rows)} lançamento(s)).'

    # 3. Movimentações por data específica ("Somente dia 09/11", "oq paguei nesse dia", "o que gastei ontem")
    has_money = bool(re.search(r'r\$|\b\d+[,.]\d{2}\b|\breais\b', raw, re.I))
    has_create_intent = bool(re.search(r'\b(lembr\w*|avise|alarme|tenho uma conta|conta a pagar|vence|vencimento|cadastrar|adicionar|parcelar)\b', plain))
    if not has_money and not has_create_intent:
        day_iso = None
        m_dt = re.search(r'\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b', raw)
        is_date_query = bool(
            re.search(r'\b(somente|so|apenas|extrato|historico|movimentac\w*|lancament\w*|gast\w*|pagu\w*|paguei|receb\w*|despes\w*|receit\w*|quero saber|o que|oq|quais|ver|mostrar|mostra)\b', plain)
            or re.fullmatch(r'(?:dia\s+)?\d{1,2}\s+\d{1,2}(?:\s+\d{4})?', plain)
        )
        if m_dt and is_date_query:
            yr_s = m_dt.group(3) or str(db.now().year)
            try:
                day_iso = db.parse_date(f'{int(m_dt.group(1)):02d}/{int(m_dt.group(2)):02d}/{yr_s}')
            except ValueError:
                day_iso = None
        elif re.search(r'\b(nesse dia|naquele dia|desse dia|daquele dia|nesta data|nessa data)\b', plain) and bot_data:
            saved = bot_data.get('last_queried_date')
            if saved and db.now().timestamp() - saved[1] <= 600:
                day_iso = saved[0]
        elif re.search(r'\b(o que|oq|quais)\s+(?:eu\s+)?(?:paguei|gastei|recebi|movimentei|lancei)\s+(hoje|ontem)\b', plain):
            m_rel = re.search(r'\b(hoje|ontem)\b', plain)
            today = db.now().date()
            day_iso = today.isoformat() if m_rel.group(1) == 'hoje' else (today - timedelta(days=1)).isoformat()

        if day_iso:
            if bot_data is not None:
                bot_data['last_queried_date'] = (day_iso, db.now().timestamp())
            kind = None
            if re.search(r'\b(paguei|gastei|despes\w*|gast\w*|pagament\w*)\b', plain) and not re.search(r'\b(receb\w*|receit\w*)\b', plain):
                kind = 'despesa'
            elif re.search(r'\b(receb\w*|receit\w*|entrad\w*)\b', plain) and not re.search(r'\b(paguei|gastei|despes\w*|gast\w*)\b', plain):
                kind = 'receita'
            return format_day_transactions(day_iso, kind=kind)

    # 4. Status de pagamento de conta no mês ("já paguei o celular?", "já foi pago a conta do celular esse mês?")
    m_paid = re.search(
        r'(?:ja\s+(?:foi\s+pag[oa]|paguei|esta\s+pag[oa]|consta\s+como\s+pag[oa])|foi\s+pag[oa])\s+(?:a\s+|o\s+)?(?:conta\s+(?:de|do|da)\s+)?(.+?)(?:\s+(?:este|esse|neste|nesse|no)\s+mes)?$',
        plain,
    )
    if m_paid and not has_money:
        term = re.sub(r'^(?:de|do|da|a|o)\s+', '', m_paid.group(1).strip())
        if 3 <= len(term) <= 45:
            cur_m = db.now().strftime('%Y-%m')
            cur_br = f'{cur_m[5:]}/{cur_m[:4]}'
            with db.conn() as c:
                all_month_debts = [dict(r) for r in c.execute(
                    '''SELECT d.*, MAX(dp.paid_at) AS paid_at
                       FROM debts d LEFT JOIN debt_payments dp ON dp.debt_id = d.id
                       WHERE substr(d.due_date,1,7)=? OR substr(dp.paid_at,1,7)=?
                       GROUP BY d.id ORDER BY d.due_date, d.id''',
                    (cur_m, cur_m),
                )]
                month_txs = [dict(r) for r in c.execute(
                    "SELECT * FROM transactions WHERE kind='despesa' AND substr(occurred_at,1,7)=? ORDER BY occurred_at DESC",
                    (cur_m,),
                )]
            matched_debts = [d for d in all_month_debts if term in normalized(d['title'])]
            matched_txs = [t for t in month_txs if term in normalized(t['description']) or term in normalized(t['category'])]
            if matched_debts or matched_txs:
                lines = [f'🔎 *Status de "{term}" em {cur_br}:*\n']
                for d in matched_debts:
                    rem = d['original_amount'] - d['paid_amount']
                    if rem <= 0:
                        dt_p = db.short_date(d['paid_at']) if d.get('paid_at') else db.short_date(d['due_date'])
                        lines.append(f'✅ *PAGA* — #{d["id"]} {d["title"]} (`{db.brl(d["original_amount"])}`, paga em `{dt_p}`)')
                    else:
                        lines.append(f'⏳ *EM ABERTO* — #{d["id"]} {d["title"]} (falta `{db.brl(db.monthly_due_amount(d))}`, vence `{db.short_date(d["due_date"])}`)')
                if not matched_debts:
                    for t in matched_txs[:5]:
                        lines.append(f'✅ *PAGO* — #{t["id"]} {db.short_date(t["occurred_at"])} `{db.brl(t["amount"])}` | {t["category"]} — {t["description"]}')
                return '\n'.join(lines)

    # 5. Simulador determinístico ("Posso gastar 150 hoje?", "Posso parcelar 300 em 3x?")
    sim_req = parse_simulation_request(raw)
    if sim_req:
        amt_c, inst_n, first_d = sim_req
        return format_simulation_result(db.simulate_purchase(amt_c, installments=inst_n, first_due_iso=first_d))
    return None
