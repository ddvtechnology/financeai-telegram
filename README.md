# FinanceAI — Agente Financeiro Inteligente

Agente financeiro pessoal no Telegram com banco **SQLite local ACID**, planejamento cronológico dia a dia, consultas determinísticas sem alucinação e leitura de comprovantes/boletos (fotos e PDFs). A interação principal é **conversar naturalmente**; os botões servem apenas como atalhos rápidos.

## Recursos principais

- **Linguagem natural com confirmação obrigatória**: diga *"Gastei R$ 45,90 no almoço"*, *"Recebi R$ 1.870 de salário"*, *"Tenho uma conta de luz de R$ 120 dia 28"* ou *"Me lembra amanhã às 9h de pagar o aluguel"*. Nada é salvo sem você tocar em **Confirmar registro**.
- **Agenda unificada de contas a pagar (fixas + parcelas + avulsas)**: ao consultar qualquer mês (`📅 Contas a pagar`) ou qualquer subperíodo no chat (*"quanto tenho pra pagar na primeira quinzena de dezembro?"*, *"contas a pagar de 01/12 a 14/12"*, *"próximos 10 dias"*), todas as contas fixas e não fixas são exibidas juntas.
- **Planejamento cronológico dia a dia**: projeta todas as entradas (fixas, extras e receitas pontuais a receber) e saídas dia a dia, destacando **períodos sem entrada ainda** (ex.: contas que vencem antes do salário) e alertando qualquer vale ou saldo negativo intermediário.
- **Simulador de compras e parcelamentos**: pergunte *"Posso gastar 150 hoje?"* ou *"Posso parcelar 300 em 3x dia 20?"* para testar o impacto nos próximos 4 meses sem salvar nada.
- **Leitura multimodal de comprovantes e boletos**: envie fotos ou PDFs de PIX, cupons e boletos para extração automática via **Gemini 3.5 Flash Lite**.
- **Consultas diretas no SQLite (latência zero)**: última receita/despesa, gastos de hoje/ontem/mês, extratos por data específica (*"o que paguei dia 09/11?"*) e status de pagamento respondidos direto do banco.
- **Automações**: resumo matinal, alertas de vencimento (3 dias, 1 dia, hoje e atraso), relatório mensal em CSV, backup semanal automático do SQLite e monitoramento opcional de bateria no Termux.

> **Nota:** o saldo é calculado a partir dos registros locais no SQLite — o bot não acessa contas bancárias, não faz PIX e não realiza transferências.

---

## Modelos de IA configurados

| Papel / Modo | Provedor | Modelo padrão | Uso principal |
|---|---|---|---|
| **Roteador AI-First** | Groq | `openai/gpt-oss-20b` (`reasoning_effort=low`) | Intenção + extração estruturada de parâmetros (cota própria) |
| **Analista (Rápido)** | Groq | `openai/gpt-oss-120b` (`reasoning_effort=medium`) | Análises de planejamento, caixa e conversa (cota própria) |
| **Fallback Groq** | Groq | `qwen/qwen3.8-27b` | Reserva automática na Groq se 20B/120B atingir `429` (+200k tok/dia) |
| **Avançado (opcional)** | NVIDIA Build | `nvidia/nemotron-3-ultra-550b-a55b` | Análises financeiras complexas (opcional no `.env`) |
| **Gemini (Multimodal)** | Google AI Studio | `gemini-3.5-flash-lite` | Leitura de fotos/PDFs, chat e fallback final |

No modo **Automático**, o agente usa automaticamente os provedores cuja chave estiver preenchida no `.env` e faz fallback transparente se algum serviço ficar indisponível.

---

## 1. Criar o bot no Telegram

1. Abra o [@BotFather](https://t.me/BotFather) e envie `/newbot`.
2. Guarde o token recebido em local privado.
3. Abra a conversa privada com seu bot (o bot bloqueia grupos e outros usuários via `TELEGRAM_OWNER_ID`).

## 2. Configurar as chaves no `.env`

Copie `.env.example` para `.env` e preencha:

```ini
TELEGRAM_BOT_TOKEN=SEU_TOKEN_DO_BOTFATHER
TELEGRAM_OWNER_ID=SEU_ID_NUMERICO

# Groq (modelo rápido principal): https://console.groq.com/keys
GROQ_API_KEY=gsk_SUA_CHAVE
GROQ_MODEL=openai/gpt-oss-120b
GROQ_REASONING_EFFORT=medium

# Google Gemini (visão de fotos/PDFs + chat): https://aistudio.google.com/apikey
GEMINI_API_KEY=SUA_CHAVE_GEMINI
GEMINI_MODEL=gemini-3.5-flash-lite

# NVIDIA (opcional — modelo avançado): https://build.nvidia.com/models
NVIDIA_KEY_ULTRA=

TIMEZONE=America/Recife
MORNING_HOUR=8
```

Para descobrir seu `TELEGRAM_OWNER_ID`, preencha apenas `TELEGRAM_BOT_TOKEN`, inicie o bot, envie `/id` no chat privado e salve o número no `.env`.

## 3. Instalar no Termux (Android)

Use o Termux oficial (F-Droid ou GitHub):

```bash
pkg update && pkg upgrade -y
pkg install -y git python python-pip nano tmux termux-api
cd ~
git clone https://github.com/ddvtechnology/financeai-telegram.git
cd ~/financeai-telegram
bash install-termux.sh
nano .env
chmod 600 .env
```

Para manter rodando em segundo plano com `tmux`:

```bash
tmux new -s financeai
./run.sh
```

Para sair sem encerrar o bot: `Ctrl+B`, solte e pressione `D`. Para voltar: `tmux attach -t financeai`.

> **Alertas de bateria (opcional):** requer o app **Termux:API** da mesma fonte do Termux e `pkg install termux-api`. Desative com `BATTERY_ALERTS=0` no `.env`.

## 4. Importação opcional via JSON

Para migrar lançamentos ou contas em lote, copie [importar.example.json](importar.example.json) para `importar.json` (ignorado pelo Git) e execute:

```bash
.venv/bin/python importar.py importar.json
```

## 5. Comandos disponíveis

O uso diário funciona por conversa livre e botões, mas os comandos também estão disponíveis:

- `/start`, `/ajuda`, `/menu`, `/id`
- `/saldo`, `/dividas`, `/planejar`, `/relatorio`, `/historico`
- `/receita`, `/despesa`, `/conta`, `/pagar`, `/corrigir_conta`, `/excluir_conta`, `/apagar`, `/estornar`
- `/fixa`, `/fixas`, `/excluir_fixa`
- `/lembrete`, `/lembretes`, `/apagar_lembrete`
- `/modelo`, `/backup`, `/limpar_chat`, `/hora`, `/bateria`, `/resetar`

---

## Arquitetura do repositório

```text
financeai-telegram/
├── bot.py                # Interface Telegram, menus, confirmações, mídia e jobs
├── db.py                 # Camada SQLite ACID, integridade referencial e índices (DBA)
├── planning.py           # Motor cronológico dia a dia, contas unificadas e simulador
├── queries.py            # Consultas determinísticas diretas no SQLite (sem IA)
├── forms.py              # Fluxos interativos passo a passo via chat
├── ai.py                 # Clientes REST Groq / NVIDIA / Gemini (zero SDK compilado)
├── quick.py              # Parser determinístico offline de lançamentos
├── when.py               # Resolução de datas e horários em português
├── battery.py            # Monitoramento de bateria no Termux
├── importar.py           # Importação idempotente de dados em JSON
├── config.py             # Configuração via .env e fuso horário
├── importar.example.json # Modelo de importação anonimizado
├── install-termux.sh     # Instalador para Termux
├── run.sh                # Loop resiliente de execução com wake-lock
├── enable-boot.sh        # Inicialização opcional via Termux:Boot
├── requirements.txt      # Dependências leves (sem compilação)
└── tests/                # Suíte automatizada de testes unitários e regressão
```

## Testes e qualidade

```bash
python -m pyflakes *.py tests/*.py
python -m unittest discover -s tests -v
```
