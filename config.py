"""Configuração isolada; sem dependências compiladas para Termux."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo
try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(dotenv_path=None):
        p = Path(dotenv_path) if dotenv_path else Path('.env')
        if not p.is_file():
            return False
        for line in p.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('\'"'))
        return True

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / '.env')
DB_PATH = BASE / 'data' / 'financeai.sqlite3'
TZ_NAME = os.getenv('TIMEZONE', 'America/Recife')
try:
    TZ = ZoneInfo(TZ_NAME)
except Exception:
    # O instalador inclui tzdata; este fallback só evita erro obscuro na configuração.
    raise RuntimeError(f'Fuso horário inválido ou base tzdata ausente: {TZ_NAME}. Instale tzdata e confira TIMEZONE no .env.') from None
try:
    MORNING_HOUR = min(23, max(0, int(os.getenv('MORNING_HOUR', '8'))))
except ValueError:
    MORNING_HOUR = 8
BATTERY_ALERTS = os.getenv('BATTERY_ALERTS', '1').strip() != '0'
BATTERY_FULL_ALERT = os.getenv('BATTERY_FULL_ALERT', '1').strip() != '0'
try:
    BATTERY_LEVELS = sorted({int(x) for x in os.getenv('BATTERY_LEVELS', '20,10,5').split(',') if 0 < int(x) < 100}, reverse=True)
except ValueError:
    BATTERY_LEVELS = [20, 10, 5]
try:
    AI_TIMEOUT = max(30, int(os.getenv('AI_TIMEOUT', '180')))  # segundos de espera por resposta da IA (modelos gratuitos são lentos)
except ValueError:
    AI_TIMEOUT = 180
TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
OWNER = os.getenv('TELEGRAM_OWNER_ID', '').strip()
OWNER_ID = int(OWNER) if OWNER.isdigit() else 0
GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'
GROQ_MODEL = os.getenv('GROQ_MODEL', 'openai/gpt-oss-120b').strip() or 'openai/gpt-oss-120b'
GROQ_ROUTER_MODEL = os.getenv('GROQ_ROUTER_MODEL', 'openai/gpt-oss-20b').strip() or 'openai/gpt-oss-20b'
GROQ_FALLBACK_MODEL = os.getenv('GROQ_FALLBACK_MODEL', 'qwen/qwen3.8-27b').strip() or 'qwen/qwen3.8-27b'
GROQ_REASONING_EFFORT = os.getenv('GROQ_REASONING_EFFORT', 'medium').strip().lower()
if GROQ_REASONING_EFFORT not in ('low', 'medium', 'high'):
    GROQ_REASONING_EFFORT = 'medium'
NVIDIA_URL = 'https://integrate.api.nvidia.com/v1/chat/completions'
MODELS = {
    'rapido': (GROQ_MODEL, os.getenv('GROQ_API_KEY', '').strip()),
    'avancado': ('nvidia/nemotron-3-ultra-550b-a55b', os.getenv('NVIDIA_KEY_ULTRA', '').strip()),
    # Gemini (Google AI Studio). O nome do modelo é configurável via GEMINI_MODEL no .env.
    'gemini': (os.getenv('GEMINI_MODEL', 'gemini-3.5-flash-lite').strip() or 'gemini-3.5-flash-lite',
               os.getenv('GEMINI_API_KEY', '').strip()),
}
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
