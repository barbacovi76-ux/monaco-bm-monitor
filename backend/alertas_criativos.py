#!/usr/bin/env python3
"""
Alerta de Saturação de Criativos — Monaco Agency
Consulta a Meta Graph API e envia alerta no grupo de operações via WhatsApp
quando algum anúncio ativo atingir frequência ≥ 2.5 (alerta) ou ≥ 3.0 (crítico).

Executar diariamente (Railway scheduler ou cron):
  python alertas_criativos.py

Variáveis de ambiente necessárias:
  META_TOKEN      — token da Meta API (obrigatório)
  WPP_API_URL     — URL da Evolution API
  WPP_API_KEY     — chave da Evolution API
  WPP_INSTANCIA   — nome da instância WhatsApp
  GRUPO_OPERACOES — ID do grupo (ex: 120363403884174816@g.us)
"""

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# ── LOGGING ──────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
log = logging.getLogger(__name__)

# ── CONFIGURAÇÃO ─────────────────────────────────────────────────

BACKEND_DIR   = Path(__file__).parent
API_VERSION   = "v19.0"

META_TOKEN    = os.getenv("META_TOKEN", "")
WPP_URL       = os.getenv("WPP_API_URL",    "https://evolution-api-production-2227.up.railway.app")
WPP_KEY       = os.getenv("WPP_API_KEY",    "monaco123")
WPP_INSTANCIA = os.getenv("WPP_INSTANCIA",  "teste")
GRUPO_OPS     = os.getenv("GRUPO_OPERACOES", "120363403884174816@g.us")

FREQ_ALERTA   = 2.5   # aviso amarelo
FREQ_CRITICO  = 3.0   # crítico vermelho

# Janela horária de alerta: 09h–21h BRT
BRT = timezone(timedelta(hours=-3))
HORA_INICIO = 9
HORA_FIM    = 21

# Anti-duplicata: não reenvia o mesmo alerta no mesmo dia
LOG_PATH = BACKEND_DIR / "alertas_criativos_enviados.json"

# Período padrão: últimos 7 dias
DIAS_PERIODO = 7


# ── HELPERS ──────────────────────────────────────────────────────

def hora_brt() -> datetime:
    return datetime.now(BRT)


def dentro_janela() -> bool:
    h = hora_brt().hour
    return HORA_INICIO <= h < HORA_FIM


def carregar_log() -> dict:
    if LOG_PATH.exists():
        try:
            return json.loads(LOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def salvar_log(dados: dict):
    LOG_PATH.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")


def semana_atual() -> str:
    """Retorna a chave da semana atual no formato YYYY-WNN."""
    hoje = hora_brt().date()
    ano, semana, _ = hoje.isocalendar()
    return f"{ano}-W{semana:02d}"


def ja_alertado_semana(log_dados: dict, ad_id: str, nivel: str) -> bool:
    sem = semana_atual()
    return log_dados.get(ad_id, {}).get("semana") == sem and log_dados[ad_id].get("nivel") == nivel


def marcar_alertado(log_dados: dict, ad_id: str, nivel: str, ad_name: str, conta: str):
    log_dados[ad_id] = {
        "semana":   semana_atual(),
        "nivel":    nivel,
        "ad_name":  ad_name,
        "conta":    conta,
    }


def fmt_num(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


# ── META API ─────────────────────────────────────────────────────

def contas_ativas_config() -> set:
    """Retorna conjunto de account_ids marcados como ativo=true no config.json."""
    cfg_path = BACKEND_DIR / "config.json"
    if not cfg_path.exists():
        return set()
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        ids = set()
        for c in cfg.get("contas", []):
            if c.get("ativo", True):
                aid = c.get("account_id", "")
                # normaliza: remove prefixo "act_" para comparar com a API
                ids.add(aid.replace("act_", ""))
        return ids
    except Exception as e:
        log.warning(f"Não foi possível ler config.json: {e}")
        return set()


def buscar_contas(token: str) -> list:
    """Retorna apenas as contas ativas no config.json (com account_status=1 na API)."""
    ids_permitidos = contas_ativas_config()
    if not ids_permitidos:
        log.warning("config.json vazio ou ausente — buscando todas as contas da BM.")

    url = (
        f"https://graph.facebook.com/{API_VERSION}/me/adaccounts"
        f"?fields=id,name,account_status&limit=200&access_token={token}"
    )
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        raise ValueError(f"Meta API erro: {d['error']['message']}")

    contas = []
    for c in d.get("data", []):
        if c.get("account_status") != 1:
            continue
        # filtra pelo config quando ele estiver disponível
        if ids_permitidos:
            account_num = c["id"].replace("act_", "")
            if account_num not in ids_permitidos:
                continue
        contas.append(c)
    return contas


def buscar_insights_conta(token: str, account_id: str, since: str, until: str) -> list:
    """Retorna insights de frequência por anúncio para uma conta."""
    url = (
        f"https://graph.facebook.com/{API_VERSION}/{account_id}/insights"
        f"?fields=ad_id,ad_name,adset_name,campaign_name,frequency,reach,impressions,spend"
        f"&level=ad"
        f"&time_range={{\"since\":\"{since}\",\"until\":\"{until}\"}}"
        f"&filtering=[{{\"field\":\"ad.effective_status\",\"operator\":\"IN\",\"value\":[\"ACTIVE\"]}}]"
        f"&limit=500"
        f"&access_token={token}"
    )
    try:
        r = requests.get(url, timeout=25)
        r.raise_for_status()
        d = r.json()
        if "error" in d:
            log.warning(f"[{account_id}] API erro: {d['error']['message']}")
            return []
        return d.get("data", [])
    except Exception as e:
        log.warning(f"[{account_id}] falha ao buscar insights: {e}")
        return []


# ── WHATSAPP ─────────────────────────────────────────────────────

def enviar_whatsapp(numero: str, mensagem: str) -> bool:
    url = f"{WPP_URL}/message/sendText/{WPP_INSTANCIA}"
    headers = {"apikey": WPP_KEY, "Content-Type": "application/json"}
    payload = {"number": numero, "textMessage": {"text": mensagem}}
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        r.raise_for_status()
        log.info(f"WhatsApp enviado para {numero}")
        return True
    except Exception as e:
        log.error(f"Falha WhatsApp: {e}")
        return False


# ── MONTAR MENSAGEM ───────────────────────────────────────────────

def montar_mensagem(criticos: list, alertas: list, periodo_label: str) -> str:
    data = hora_brt().strftime("%d/%m/%Y")
    linhas = [
        f"🔔 *Relatório de Criativos — BOB*",
        f"📅 {data} · Últimos {DIAS_PERIODO} dias",
        "",
    ]

    if criticos:
        linhas.append(f"🔴 *SATURADOS — Renovar agora (freq ≥ {FREQ_CRITICO:.1f}):*")
        for a in criticos:
            conta = a['conta_nome'][:35]
            nome  = a['ad_name'][:55]
            linhas.append(f"• [{conta}] {nome}\n  Freq: *{a['freq']:.2f}* | Alcance: {fmt_num(a['reach'])}")
        linhas.append("")

    if alertas:
        linhas.append(f"🟡 *ALERTA — Preparar renovação (freq {FREQ_ALERTA:.1f}–{FREQ_CRITICO - 0.1:.1f}):*")
        for a in alertas:
            conta = a['conta_nome'][:35]
            nome  = a['ad_name'][:55]
            linhas.append(f"• [{conta}] {nome}\n  Freq: *{a['freq']:.2f}* | Alcance: {fmt_num(a['reach'])}")
        linhas.append("")

    total = len(criticos) + len(alertas)
    linhas.append(f"📊 {len(criticos)} saturado(s) · {len(alertas)} em alerta · {total} no total")
    linhas.append("👉 https://barbacovi76-ux.github.io/monaco-bm-monitor/frontend/criativos.html")

    return "\n".join(linhas)


# ── PRINCIPAL ─────────────────────────────────────────────────────

def rodar():
    log.info("=== Alerta de Saturação de Criativos iniciado ===")

    # 1. Validar token
    token = META_TOKEN
    if not token:
        cfg_path = BACKEND_DIR / "config.json"
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                contas_cfg = cfg.get("contas") or cfg.get("meta", {}).get("contas", [])
                if contas_cfg:
                    token = contas_cfg[0].get("access_token", "")
            except Exception:
                pass
    if not token:
        log.error("META_TOKEN não definido. Abortando.")
        sys.exit(1)

    # 2. Datas do período
    hoje  = hora_brt().date()
    since = (hoje - timedelta(days=DIAS_PERIODO)).isoformat()
    until = hoje.isoformat()
    periodo_label = f"últimos {DIAS_PERIODO} dias"
    log.info(f"Período: {since} → {until}")

    # 4. Buscar contas
    try:
        contas = buscar_contas(token)
        log.info(f"Contas ativas encontradas: {len(contas)}")
    except Exception as e:
        log.error(f"Erro ao buscar contas: {e}")
        sys.exit(1)

    if not contas:
        log.info("Nenhuma conta ativa. Encerrando.")
        sys.exit(0)

    # 5. Coletar insights
    todos_ads: list[dict] = []
    for c in contas:
        insights = buscar_insights_conta(token, c["id"], since, until)
        for ins in insights:
            todos_ads.append({
                "ad_id":        ins.get("ad_id", ""),
                "ad_name":      ins.get("ad_name", "?"),
                "adset_name":   ins.get("adset_name", "?"),
                "campaign_name":ins.get("campaign_name", "?"),
                "conta_id":     c["id"],
                "conta_nome":   c["name"],
                "freq":         float(ins.get("frequency", 0)),
                "reach":        int(ins.get("reach", 0)),
                "impressions":  int(ins.get("impressions", 0)),
                "spend":        float(ins.get("spend", 0)),
            })
        log.info(f"  {c['name']}: {len(insights)} ad(s) com dados")

    log.info(f"Total de anúncios com dados: {len(todos_ads)}")

    # 6. Classificar
    criticos = sorted(
        [a for a in todos_ads if a["freq"] >= FREQ_CRITICO],
        key=lambda x: -x["freq"]
    )
    alertas = sorted(
        [a for a in todos_ads if FREQ_ALERTA <= a["freq"] < FREQ_CRITICO],
        key=lambda x: -x["freq"]
    )

    log.info(f"Saturados (≥{FREQ_CRITICO}): {len(criticos)}")
    log.info(f"Em alerta ({FREQ_ALERTA}–{FREQ_CRITICO}): {len(alertas)}")

    if not criticos and not alertas:
        log.info("Nenhum criativo saturado ou em alerta. Nada a enviar.")
        return

    # 7. Anti-duplicata — filtrar ads já alertados hoje no mesmo nível
    log_dados = carregar_log()
    novos_criticos = [a for a in criticos if not ja_alertado_semana(log_dados, a["ad_id"], "critico")]
    novos_alertas  = [a for a in alertas  if not ja_alertado_semana(log_dados, a["ad_id"], "alerta")]

    if not novos_criticos and not novos_alertas:
        log.info("Todos os alertas já foram enviados hoje. Nada a reenviar.")
        return

    # 8. Enviar WhatsApp
    msg = montar_mensagem(novos_criticos, novos_alertas, periodo_label)
    log.info(f"Enviando alerta para {GRUPO_OPS}…")
    enviado = enviar_whatsapp(GRUPO_OPS, msg)

    # 9. Registrar no log
    if enviado:
        for a in novos_criticos:
            marcar_alertado(log_dados, a["ad_id"], "critico", a["ad_name"], a["conta_nome"])
        for a in novos_alertas:
            marcar_alertado(log_dados, a["ad_id"], "alerta",  a["ad_name"], a["conta_nome"])
        salvar_log(log_dados)
        log.info(f"Log atualizado: {len(novos_criticos)} críticos + {len(novos_alertas)} alertas registrados.")
    else:
        log.error("Falha no envio — log NÃO foi atualizado (tentará novamente na próxima execução).")


if __name__ == "__main__":
    rodar()
