"""Fluxos interativos guiados (edição e cadastro passo a passo via chat)."""
import re
from datetime import datetime

import db
from config import TZ
from queries import format_simulation_result, normalized, parse_simulation_request


def _parse_br_date_in_text(text):
    """Extrai (iso_date, remaining_text) se houver DD/MM ou DD/MM/AAAA em `text`."""
    m_dt = re.search(r'\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b', text)
    if not m_dt:
        return None, text
    day_s, mon_s, yr_s = m_dt.group(1), m_dt.group(2), m_dt.group(3) or str(db.now().year)
    iso = db.parse_date(f'{int(day_s):02d}/{int(mon_s):02d}/{yr_s}')
    rest = (text[:m_dt.start()] + ' ' + text[m_dt.end():]).strip()
    return iso, rest


def _extract_last_amount(text):
    tokens = [t for t in text.split() if re.search(r'\d', t)]
    return db.money_to_cents(tokens[-1] if tokens else text)


async def handle_edit_state(update, context, user_id, prompt, shortcut, edit_states, edit_state, say, ask_confirmation):
    """Processa o passo atual de um formulário interativo.
    Retorna `(handled: bool, prompt: str)` — quando `handled=False`, o fluxo cai para a IA com `prompt`."""
    if shortcut in {'cancelar', 'cancela', 'sair', 'parar', 'nao'}:
        edit_states.pop(user_id, None)
        await say(update, 'Operação cancelada.')
        return True, prompt

    mode = edit_state.get('mode')

    if mode == 'new_debt':
        try:
            due_iso, rest = _parse_br_date_in_text(prompt)
        except ValueError as exc:
            await say(update, f'Data inválida: {exc}. Digite no formato DD/MM/AAAA.')
            return True, prompt
        amt_tokens = [t for t in rest.split() if re.search(r'\d', t)]
        if due_iso and amt_tokens:
            try:
                amt_str = amt_tokens[-1]
                amount = db.money_to_cents(amt_str)
                title = rest.replace(amt_str, '', 1).replace('R$', '').strip(' -–—')
                if title:
                    edit_states.pop(user_id, None)
                    action = {'type': 'debt', 'amount': amount, 'due_date': due_iso, 'title': title}
                    await ask_confirmation(
                        update, context, action,
                        f'Confira a conta antes de salvar:\n\nConta: {title}\nValor: {db.brl(amount)}\n'
                        f'Vencimento: {db.short_date(due_iso)}\n\nPosso adicionar à sua lista de contas a pagar?',
                    )
                    return True, prompt
            except ValueError:
                pass
        edit_states.pop(user_id, None)
        return False, f'Tenho uma conta a pagar: {prompt}'

    if mode == 'new_rec':
        rest = prompt
        w_map = {'segunda': 0, 'terca': 1, 'terça': 1, 'quarta': 2, 'quinta': 3, 'sexta': 4, 'sabado': 5, 'sábado': 5, 'domingo': 6}
        weekday_val = None
        for w_word, w_idx in w_map.items():
            if re.search(rf'\b{w_word}(?:-feira)?\b', rest, re.I):
                weekday_val = w_idx
                rest = re.sub(rf'\b(?:toda\s+)?{w_word}(?:-feira)?\b', ' ', rest, flags=re.I).strip()
                break
        day_val = None
        if weekday_val is None:
            m_day = re.search(r'\b(?:todo\s+)?dia\s+(\d{1,2})\b', rest, re.I)
            if m_day:
                day_val = int(m_day.group(1))
                rest = (rest[:m_day.start()] + ' ' + rest[m_day.end():]).strip()
        num_tokens = [t for t in rest.split() if re.search(r'\d', t)]
        if day_val is None and weekday_val is None and len(num_tokens) >= 2:
            for tok in reversed(num_tokens):
                if re.fullmatch(r'\d{1,2}', tok) and 1 <= int(tok) <= 30:
                    day_val = int(tok)
                    rest = re.sub(rf'\b{tok}\b', ' ', rest, count=1).strip()
                    num_tokens = [t for t in rest.split() if re.search(r'\d', t)]
                    break
        if (day_val is not None or weekday_val is not None) and num_tokens:
            try:
                amt_str = num_tokens[-1]
                amount = db.money_to_cents(amt_str)
                title = rest.replace(amt_str, '', 1).replace('R$', '').strip(' -–—')
                if title:
                    edit_states.pop(user_id, None)
                    w_names = ('segunda-feira', 'terça-feira', 'quarta-feira', 'quinta-feira', 'sexta-feira', 'sábado', 'domingo')
                    when_desc = f'toda {w_names[weekday_val]}' if weekday_val is not None else f'todo dia {day_val:02d}'
                    action = {'type': 'recurring_add', 'title': title, 'amount': amount, 'day': day_val or 1, 'weekday': weekday_val}
                    await ask_confirmation(
                        update, context, action,
                        f'Cadastrar nova conta fixa?\n\nConta: {title}\nValor: {db.brl(amount)}\nFrequência: {when_desc}',
                    )
                    return True, prompt
            except ValueError as exc:
                await say(update, f'Dados inválidos: {exc}')
                return True, prompt
        await say(update, 'Informe o nome, valor e o dia (1 a 30) ou dia da semana. Exemplo: `Faculdade 570,00 dia 10`')
        return True, prompt

    if mode == 'installment_title':
        title = prompt.strip()
        if not title:
            await say(update, 'Informe o nome da dívida/compra (ex.: `Tênis Nike`).')
            return True, prompt
        edit_state.update(mode='installment_amount', title=title, updated_at=db.now().timestamp())
        await say(update, f'📌 *{title}*\n\nQual é o **valor total** da compra?\n• Exemplo: `100,00` ou `100`')
        return True, prompt

    if mode == 'installment_amount':
        try:
            total_cents = _extract_last_amount(prompt)
        except ValueError:
            await say(update, 'Valor inválido. Digite o valor total (ex.: `100,00`):')
            return True, prompt
        edit_state.update(mode='installment_count', total_amount=total_cents, updated_at=db.now().timestamp())
        await say(update, f'💰 *Total:* `{db.brl(total_cents)}`\n\nEm **quantas parcelas** deseja dividir?\n• Exemplo: `2`, `3`, `10`')
        return True, prompt

    if mode == 'installment_count':
        m_count = re.search(r'\b(\d{1,2})\b', prompt)
        if not m_count or int(m_count.group(1)) <= 0:
            await say(update, 'Número de parcelas inválido. Digite quantas parcelas (ex.: `2` ou `3`):')
            return True, prompt
        count = int(m_count.group(1))
        if count > 48:
            await say(update, 'O limite máximo é de 48 parcelas.')
            return True, prompt
        base_part, rem_part = divmod(edit_state['total_amount'], count)
        part_sample = base_part + (1 if rem_part > 0 else 0)
        edit_state.update(mode='installment_due', count=count, updated_at=db.now().timestamp())
        await say(
            update,
            f'🔢 *Dividir em {count}x de aprox.* `{db.brl(part_sample)}`\n\n'
            'Qual é a **data de vencimento da 1ª parcela**?\n• Exemplo: `20/11/2026` ou `20/11`\n'
            '*(As parcelas seguintes vencerão automaticamente no mesmo dia de cada mês)*',
        )
        return True, prompt

    if mode == 'installment_due':
        try:
            first_due, _ = _parse_br_date_in_text(prompt)
        except ValueError as exc:
            await say(update, f'Data inválida: {exc}. Digite DD/MM/AAAA (ex.: `20/11/2026`):')
            return True, prompt
        if not first_due:
            await say(update, 'Data não reconhecida. Informe no formato DD/MM/AAAA (ex.: `20/11/2026`):')
            return True, prompt

        title, total_cents, count = edit_state['title'], edit_state['total_amount'], edit_state['count']
        edit_states.pop(user_id, None)
        base_val, remainder = divmod(total_cents, count)
        installments, cur_due = [], first_due
        lines_preview = [f'🔢 *Dívida Parcelada — {title}*', f'💰 *Total:* `{db.brl(total_cents)}` em *{count} parcelas*:\n']
        for idx in range(1, count + 1):
            part_amount = base_val + (1 if idx <= remainder else 0)
            part_title = f'{title} [{idx}/{count}]'
            installments.append({'title': part_title, 'amount': part_amount, 'due_date': cur_due})
            lines_preview.append(f'• {part_title}: `{db.brl(part_amount)}` — 🗓 `{db.short_date(cur_due)}`')
            cur_due = db._next_month_due(cur_due)

        first_m = first_due[:7]
        cp_before = db.cumulative_planning(first_m)
        after_balance = cp_before['closing_balance'] - installments[0]['amount']
        lines_preview.append(
            f'\n🧭 *Impacto no Planejamento de {first_m[5:]}/{first_m[:4]}:*\n'
            f'• Sobra projetada antes: `{db.brl(cp_before["closing_balance"])}`\n'
            f'• Sobra projetada após 1ª parcela: `{db.brl(after_balance)}`\n'
            '*(Cada mês descontará apenas a sua respectiva parcela)*\n'
            '\nPosso cadastrar todas essas parcelas na sua lista de contas a pagar?'
        )
        await ask_confirmation(update, context, {'type': 'debt_installments', 'title': title, 'installments': installments}, '\n'.join(lines_preview))
        return True, prompt

    if mode == 'new_rem':
        edit_states.pop(user_id, None)
        m_rem = re.match(r'^(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2})\s+(.+)$', prompt.strip(), re.S)
        if m_rem:
            try:
                dt = datetime.strptime(m_rem.group(1) + ' ' + m_rem.group(2), '%d/%m/%Y %H:%M').replace(tzinfo=TZ)
                if dt <= db.now():
                    await say(update, 'Informe data e hora futuras.')
                    return True, prompt
                action = {'type': 'reminder', 'due_at': dt.isoformat(), 'content': m_rem.group(3).strip()}
                await ask_confirmation(
                    update, context, action,
                    f'Confira o lembrete:\n\nLembrar: {m_rem.group(3).strip()}\nQuando: {m_rem.group(1)} às {m_rem.group(2)}\n\nPosso salvar esse lembrete?',
                )
                return True, prompt
            except ValueError as exc:
                await say(update, f'Data inválida: {exc}')
                return True, prompt
        return False, f'Me lembra: {prompt}'

    if mode == 'new_exp':
        try:
            exp_iso, rest = _parse_br_date_in_text(prompt)
        except ValueError as exc:
            await say(update, f'Data inválida: {exc}. Use DD/MM/AAAA.')
            return True, prompt
        amt_tokens = [t for t in rest.split() if re.search(r'\d', t)]
        if exp_iso and amt_tokens:
            try:
                amt_str = amt_tokens[-1]
                amount = db.money_to_cents(amt_str)
                title = rest.replace(amt_str, '', 1).replace('R$', '').strip(' -–—')
                if title:
                    edit_states.pop(user_id, None)
                    cat = 'Salário' if any(w in normalized(title) for w in ('13', 'decimo', 'ferias', 'sal')) else 'Renda Extra'
                    action = {'type': 'expected_income_add', 'title': title, 'amount': amount, 'expected_date': exp_iso, 'category': cat}
                    await ask_confirmation(
                        update, context, action,
                        f'Agendar receita pontual a receber?\n\nDescrição: {title}\nValor: {db.brl(amount)}\nData prevista: {db.short_date(exp_iso)}',
                    )
                    return True, prompt
            except ValueError as exc:
                await say(update, f'Dados inválidos: {exc}')
                return True, prompt
        await say(update, 'Informe descrição, valor e data. Exemplo: `13º Salário 800,00 30/11/2026`')
        return True, prompt

    if mode == 'set_budget':
        raw_b = prompt.strip().replace('R$', '').replace(' ', '')
        if raw_b in ('0', '0,00', '0.00'):
            edit_states.pop(user_id, None)
            db.set_variable_budget(0)
            await say(update, '✅ Meta de gastos avulsos desativada. O planejamento voltará a exibir apenas o ritmo real.')
            return True, prompt
        try:
            cents = _extract_last_amount(prompt)
            edit_states.pop(user_id, None)
            db.set_variable_budget(cents)
            await say(update, f'✅ Meta mensal de gastos avulsos definida em `{db.brl(cents)}/mês`! Já está ativa no seu *🧭 Planejamento*.')
        except ValueError as exc:
            await say(update, f'Valor inválido: {exc}. Digite o valor mensal (ex.: `400,00`) ou `0` para desativar.')
        return True, prompt

    if mode == 'reconcile':
        try:
            raw_s = prompt.strip().replace('R$', '').replace(' ', '')
            real_cents = 0 if raw_s in ('0', '0,00', '0.00') else _extract_last_amount(prompt)
            edit_states.pop(user_id, None)
            cur_bal = db.summary()['total']
            diff = real_cents - cur_bal
            if diff == 0:
                await say(update, f'✅ Seu saldo no FinanceAI (`{db.brl(cur_bal)}`) já está **100% igual** ao saldo real informado!')
                return True, prompt
            kind, amt = ('receita' if diff > 0 else 'despesa'), abs(diff)
            action = {'type': 'transaction', 'kind': kind, 'amount': amt, 'category': 'Ajuste', 'description': 'Ajuste de Saldo', 'occurred_date': None}
            await ask_confirmation(
                update, context, action,
                f'🎯 Conferência de Saldo:\n\n• No FinanceAI: {db.brl(cur_bal)}\n'
                f'• Saldo real informado: {db.brl(real_cents)}\n'
                f'• Diferença: {"+" if diff > 0 else "-"}{db.brl(amt)}\n\n'
                f'Posso lançar uma {kind} de {db.brl(amt)} (Ajuste de Saldo) para igualar?',
            )
        except ValueError as exc:
            await say(update, f'Valor inválido: {exc}. Digite seu saldo real (ex.: `1250,40`).')
        return True, prompt

    if mode == 'sim_spend':
        edit_states.pop(user_id, None)
        sim_req = parse_simulation_request(f'simular {prompt}')
        if not sim_req:
            await say(update, 'Não entendi o valor. Tente algo como `150` ou `300 em 3x dia 20`.')
            return True, prompt
        await say(update, format_simulation_result(db.simulate_purchase(sim_req[0], installments=sim_req[1], first_due_iso=sim_req[2])))
        return True, prompt

    if mode == 'new_inc':
        rest = prompt
        day_val = None
        m_day = re.search(r'\b(?:todo\s+)?dia\s+(\d{1,2})\b', rest, re.I)
        if m_day:
            day_val = int(m_day.group(1))
            rest = (rest[:m_day.start()] + ' ' + rest[m_day.end():]).strip()
        num_tokens = [t for t in rest.split() if re.search(r'\d', t)]
        if day_val is None and len(num_tokens) >= 2:
            for tok in reversed(num_tokens):
                if re.fullmatch(r'\d{1,2}', tok) and 1 <= int(tok) <= 30:
                    day_val = int(tok)
                    rest = re.sub(rf'\b{tok}\b', ' ', rest, count=1).strip()
                    num_tokens = [t for t in rest.split() if re.search(r'\d', t)]
                    break
        if day_val is not None and 1 <= day_val <= 30 and num_tokens:
            try:
                amt_str = num_tokens[-1]
                amount = db.money_to_cents(amt_str)
                title = rest.replace(amt_str, '', 1).replace('R$', '').strip(' -–—')
                if title:
                    edit_states.pop(user_id, None)
                    cat = 'Salário' if 'sal' in normalized(title) else 'Renda Fixa'
                    action = {'type': 'fixed_income_add', 'title': title, 'amount': amount, 'day': day_val, 'category': cat}
                    await ask_confirmation(
                        update, context, action,
                        f'Cadastrar nova receita fixa?\n\nFonte: {title}\nValor: {db.brl(amount)}\nDia do mês: {day_val:02d}',
                    )
                    return True, prompt
            except ValueError as exc:
                await say(update, f'Dados inválidos: {exc}')
                return True, prompt
        await say(update, 'Informe o nome, valor e dia (1 a 30). Exemplo: `Aluguel Kitnet 600,00 dia 5`')
        return True, prompt

    if 'cap_debt_id' in edit_state:
        debt_id = edit_state['cap_debt_id']
        d = next((row for row in db.get_debts() if row['id'] == debt_id), None)
        if not d:
            edit_states.pop(user_id, None)
            await say(update, 'Conta não encontrada.')
            return True, prompt
        raw_c = prompt.strip().replace('R$', '').replace(' ', '')
        try:
            cap_cents = 0 if raw_c in ('0', '0,00', '0.00') else _extract_last_amount(prompt)
        except ValueError as exc:
            await say(update, f'Valor inválido: {exc}. Digite o valor mensal (ex.: `100,00`) ou `0` para remover o teto.')
            return True, prompt
        edit_states.pop(user_id, None)
        action = {'type': 'debt_set_cap', 'debt_id': debt_id, 'title': d['title'], 'cap_cents': cap_cents}
        msg_cap = (f'Remover o teto mensal de “{d["title"]}” (passar a cobrar o saldo integral)?'
                   if cap_cents == 0 else f'Definir teto mensal de {db.brl(cap_cents)}/mês para “{d["title"]}”?')
        await ask_confirmation(update, context, action, msg_cap)
        return True, prompt

    if 'inc_id' in edit_state:
        try:
            new_amt = _extract_last_amount(prompt)
            inc_id = edit_state['inc_id']
            inc = next((r for r in db.get_fixed_incomes(active_only=False) if r['id'] == inc_id), None)
            edit_states.pop(user_id, None)
            if not inc:
                await say(update, 'Receita fixa não encontrada.')
                return True, prompt
            action = {'type': 'fixed_income_edit', 'inc_id': inc_id, 'title': inc['title'], 'new_amount': new_amt}
            await ask_confirmation(
                update, context, action,
                f'Alterar valor da receita fixa #{inc_id} ({inc["title"]})?\n\nDe: {db.brl(inc["amount"])}\nPara: {db.brl(new_amt)}',
            )
        except ValueError as exc:
            await say(update, f'Valor inválido: {exc}. Digite apenas o valor, por exemplo: 950,00')
        return True, prompt

    if 'tx_id' in edit_state:
        tx_id = edit_state['tx_id']
        tx = db.get_transaction(tx_id)
        if not tx or tx['debt_id']:
            edit_states.pop(user_id, None)
            await say(update, 'Lançamento não encontrado ou protegido.')
            return True, prompt
        try:
            new_date, rest = _parse_br_date_in_text(prompt.strip())
        except ValueError as exc:
            await say(update, f'Data inválida: {exc}. Digite no formato DD/MM/AAAA.')
            return True, prompt
        new_amt = None
        amt_tokens = [t for t in rest.split() if re.fullmatch(r'(?:r\$\s*)?\d+(?:[.,]\d{1,2})?', t, re.I)]
        if amt_tokens:
            try:
                new_amt = db.money_to_cents(amt_tokens[0])
                rest = rest.replace(amt_tokens[0], '', 1).replace('R$', '').strip(' -–—')
            except ValueError:
                new_amt = None
        new_desc = rest.strip() or None
        if new_amt is None and new_date is None and new_desc is None:
            await say(update, 'Informe o novo valor, nova data ou nova descrição (ou `cancelar`).')
            return True, prompt
        edit_states.pop(user_id, None)
        action = {
            'type': 'tx_edit', 'tx_id': tx_id,
            'amount': new_amt if new_amt is not None else tx['amount'],
            'occurred_date': new_date or tx['occurred_at'][:10],
            'description': new_desc if new_desc is not None else tx['description'],
            'category': tx['category'],
        }
        await ask_confirmation(
            update, context, action,
            f'Confirmar edição do lançamento #{tx_id}?\n\n• Valor: {db.brl(action["amount"])}\n'
            f'• Data: {db.short_date(action["occurred_date"])}\n• Descrição: {action["description"]}',
        )
        return True, prompt

    if 'rec_id' in edit_state:
        try:
            new_amt = _extract_last_amount(prompt)
            rec_id = edit_state['rec_id']
            rec = next((r for r in db.get_recurring(active_only=False) if r['id'] == rec_id), None)
            edit_states.pop(user_id, None)
            if not rec:
                await say(update, 'Conta fixa não encontrada.')
                return True, prompt
            action = {'type': 'recurring_edit', 'rec_id': rec_id, 'title': rec['title'], 'new_amount': new_amt}
            await ask_confirmation(
                update, context, action,
                f'Alterar valor da conta fixa #{rec_id} ({rec["title"]}) e de suas faturas em aberto?\n\n'
                f'De: {db.brl(rec["amount"])}\nPara: {db.brl(new_amt)}',
            )
        except ValueError as exc:
            await say(update, f'Valor inválido: {exc}. Digite apenas o valor, por exemplo: 20,00')
        return True, prompt

    # Edição padrão de conta (data e/ou valor)
    try:
        due_iso, rest = _parse_br_date_in_text(prompt)
    except ValueError as exc:
        await say(update, f'Data inválida: {exc}. Digite no formato DD/MM/AAAA (ex.: 15/11/2026).')
        return True, prompt
    new_amt = None
    tokens = [t for t in rest.split() if re.search(r'\d', t)]
    if tokens:
        try:
            new_amt = db.money_to_cents(tokens[-1])
        except ValueError:
            new_amt = None
    if due_iso is not None or new_amt is not None:
        debt_id = edit_state['debt_id']
        d = next((row for row in db.get_debts() if row['id'] == debt_id), None)
        edit_states.pop(user_id, None)
        if not d:
            await say(update, 'Conta não encontrada.')
            return True, prompt
        new_total = (d['paid_amount'] + new_amt) if new_amt is not None else d['original_amount']
        final_due = due_iso or d['due_date']
        action = {'type': 'debt_edit', 'debt_id': debt_id, 'title': d['title'], 'new_due_date': final_due, 'new_total': new_total}
        await ask_confirmation(
            update, context, action,
            f'Confirmar alteração da conta #{debt_id} ({d["title"]})?\n\n'
            f'• Valor restante: {db.brl(new_total - d["paid_amount"])}\n• Vencimento: {db.short_date(final_due)}',
        )
        return True, prompt
    return False, prompt
