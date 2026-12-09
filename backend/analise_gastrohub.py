"""
Análise GastroHub dos clientes food — Monaco BM Monitor

Aplica o playbook GastroHub (CPA até 10% do ticket médio + benchmarks do funil
do cardápio) a cada conta food ativa no config.json e manda um único relatório
no grupo de operações.

Uso:
  python backend/analise_gastrohub.py --modo semanal   # últimos 7 dias x 7 anteriores
  python backend/analise_gastrohub.py --modo mensal    # mês anterior x mês antes dele
  DRY_RUN=true ...                                     # só imprime, não envia

Contas food: entradas do config.json com "ativo": true e "food": true.
"""

import os
import re
import sys
import json
import time
import argparse
import logging
from datetime import date, timedelta
from pathlib import Path

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

CONFIG_PATH   = Path(__file__).parent / "config.json"
API_VER       = "v21.0"
META_TOKEN    = os.getenv("META_TOKEN", "")
WPP_API_URL   = os.getenv("WPP_API_URL", "https://evolution-api-production-2227.up.railway.app")
WPP_API_KEY   = os.getenv("WPP_API_KEY", "")
WPP_INSTANCIA = os.getenv("WPP_INSTANCIA", "teste")
GRUPO         = os.getenv("GRUPO_OPERACOES", os.getenv("GRUPO_RELATORIOS", "120363403884174816@g.us"))
DRY_RUN       = os.getenv("DRY_RUN", "false").lower() == "true"

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

# Benchmarks do playbook GastroHub
CPA_META_PCT   = 10.0   # CPA ideal = 10% do ticket
CPA_PERTO_PCT  = 15.0   # até 15% = perto da meta
CTR_MIN        = 2.0    # CTR no link (%)
CPV_MAX        = 1.0    # custo por visualização de página (R$)
ATC_MIN        = 15.0   # adição ao carrinho (% das visitas)
IC_MIN         = 60.0   # início de checkout (% de quem adicionou)
COMPRA_MIN     = 40.0   # compra (% de quem iniciou o checkout)
CONV_TOTAL_MIN = 8.0    # conversão total do cardápio (% das visitas)
FREQ_MAX_SEM   = 3.0    # frequência máxima em 7 dias
FREQ_MAX_MES   = 6.0    # frequência máxima no mês


# ── Helpers ───────────────────────────────────────────────────────────────────

def brl(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def pct(v, casas=0):
    return f"{v:.{casas}f}%".replace(".", ",")

def act(lista, tipo):
    for a in lista or []:
        if a.get("action_type") == tipo:
            return float(a.get("value", 0))
    return 0.0

def periodos(modo, hoje=None):
    hoje = hoje or date.today()
    if modo == "semanal":
        fim = hoje - timedelta(days=1)
        ini = fim - timedelta(days=6)
        ant_fim = ini - timedelta(days=1)
        ant_ini = ant_fim - timedelta(days=6)
        rotulo = f"últimos 7 dias ({ini:%d/%m} a {fim:%d/%m})"
        rotulo_ant = "7 dias anteriores"
    else:
        fim = hoje.replace(day=1) - timedelta(days=1)
        ini = fim.replace(day=1)
        ant_fim = ini - timedelta(days=1)
        ant_ini = ant_fim.replace(day=1)
        rotulo = f"{MESES[ini.month - 1]} de {ini.year}"
        rotulo_ant = MESES[ant_ini.month - 1]
    return (str(ini), str(fim)), (str(ant_ini), str(ant_fim)), rotulo, rotulo_ant


def contas_food():
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    vistos, out = set(), []
    for c in cfg.get("contas", []):
        if not (c.get("ativo") and c.get("food")):
            continue
        acc = c["account_id"] if c["account_id"].startswith("act_") else "act_" + c["account_id"]
        if acc in vistos:
            continue
        vistos.add(acc)
        nome = c.get("nome_exibicao") or c.get("nome") or acc
        nome = re.sub(r"\s+(B8|Nova|0?2)$", "", nome).strip()
        out.append({"id": acc, "nome": nome})
    return out


def insights(acc, since, until):
    url = f"https://graph.facebook.com/{API_VER}/{acc}/insights"
    params = {
        "access_token": META_TOKEN,
        "fields": "spend,impressions,frequency,inline_link_clicks,actions,action_values",
        "time_range": json.dumps({"since": since, "until": until}),
    }
    r = requests.get(url, params=params, timeout=30)
    j = r.json()
    if "error" in j:
        raise RuntimeError(j["error"].get("message", "erro")[:120])
    d = (j.get("data") or [{}])[0]
    sp = float(d.get("spend", 0) or 0)
    return dict(
        sp=sp,
        im=float(d.get("impressions", 0) or 0),
        fr=float(d.get("frequency", 0) or 0),
        lk=float(d.get("inline_link_clicks", 0) or 0),
        lpv=act(d.get("actions"), "landing_page_view"),
        atc=act(d.get("actions"), "offsite_conversion.fb_pixel_add_to_cart"),
        ic=act(d.get("actions"), "offsite_conversion.fb_pixel_initiate_checkout"),
        pu=act(d.get("actions"), "offsite_conversion.fb_pixel_purchase"),
        val=act(d.get("action_values"), "offsite_conversion.fb_pixel_purchase"),
    )


# ── Diagnóstico pelo playbook ─────────────────────────────────────────────────

def diagnosticar(x, ant, modo):
    """Retorna dict com classificação, números e texto do gargalo/ação."""
    r = {"sem_dados": False}
    if x["sp"] <= 0:
        r["sem_dados"] = True
        r["texto"] = "sem veiculação no período."
        r["classe"] = "sem"
        return r
    if x["pu"] <= 0:
        r["classe"] = "fora"
        r["cpa"] = None
        r["texto"] = f"{brl(x['sp'])} investidos e nenhuma compra registrada pelo pixel. Conferir pixel, cardápio e campanhas."
        return r

    cpa = x["sp"] / x["pu"]
    ticket = x["val"] / x["pu"] if x["val"] else 0
    cpa_pct = cpa / ticket * 100 if ticket else None
    ctr = x["lk"] / x["im"] * 100 if x["im"] else 0
    cpv = x["sp"] / x["lpv"] if x["lpv"] else None
    atc_r = x["atc"] / x["lpv"] * 100 if x["lpv"] else None
    ic_r = x["ic"] / x["atc"] * 100 if x["atc"] else None
    pu_r = x["pu"] / x["ic"] * 100 if x["ic"] else None
    tot_r = x["pu"] / x["lpv"] * 100 if x["lpv"] else None

    if cpa_pct is None:
        classe = "fora"
    elif cpa_pct <= CPA_META_PCT:
        classe = "dentro"
    elif cpa_pct <= CPA_PERTO_PCT:
        classe = "perto"
    else:
        classe = "fora"

    # Variação do CPA contra o período anterior
    var = ""
    if ant and ant["pu"] > 0 and ant["sp"] > 0:
        cpa_ant = ant["sp"] / ant["pu"]
        d = (cpa / cpa_ant - 1) * 100
        if abs(d) >= 5:
            var = f", {'subiu' if d > 0 else 'caiu'} {pct(abs(d))} contra o período anterior"
        else:
            var = ", estável contra o período anterior"

    # Gargalo principal, na ordem do diagnóstico do playbook
    freq_max = FREQ_MAX_SEM if modo == "semanal" else FREQ_MAX_MES
    gargalos = []
    if atc_r is not None and (atc_r < ATC_MIN or (tot_r is not None and tot_r < CONV_TOTAL_MIN and atc_r < 20)):
        gargalos.append(f"cardápio: só {pct(atc_r)} das visitas adicionam ao carrinho e {pct(tot_r or 0, 1)} compram. Revisar fotos, preços, combos e campeões na entrada")
    if ic_r is not None and ic_r < IC_MIN and x["ic"] <= x["atc"]:
        gargalos.append(f"carrinho para checkout: só {pct(ic_r)} de quem adiciona inicia o checkout. Testar taxa de entrega, pedido mínimo e login")
    if pu_r is not None and pu_r < COMPRA_MIN and x["pu"] <= x["ic"]:
        gargalos.append(f"checkout: só {pct(pu_r)} de quem inicia finaliza. Revisar pagamento, frete e tempo de entrega")
    if (cpv is not None and cpv > CPV_MAX * 1.5) or ctr < CTR_MIN * 0.4:
        gargalos.append(f"criativo: CTR de {pct(ctr, 2)} e {brl(cpv) if cpv else '-'} por visita ao cardápio. Criativos foodporn novos, rodando junto com os atuais")
    if x["fr"] > freq_max:
        gargalos.append(f"saturação: frequência de {str(round(x['fr'], 1)).replace('.', ',')}. Renovar criativos")

    alertas = []
    if x["ic"] > x["atc"] * 1.05 or x["pu"] > x["ic"] * 1.05:
        alertas.append("eventos do pixel fora de ordem (conferir carrinho/checkout)")

    if gargalos:
        acao = gargalos[0]
        extra = f" Também: {gargalos[1].split(':')[0]}." if len(gargalos) > 1 else ""
    else:
        acao = "funil dentro dos benchmarks. Se está performando, não mexer"
        extra = ""
    if classe == "dentro" and not gargalos:
        acao = "funil dentro dos benchmarks. Manter e avaliar projeção de escala com o cliente"

    tk_txt = f"{pct(cpa_pct)} do ticket de {brl(ticket)}" if cpa_pct is not None else "sem valor de venda no pixel"
    texto = (f"CPA de {brl(cpa)} ({tk_txt}){var}. {int(x['pu'])} compras. "
             f"Gargalo: {acao}.{extra}")
    if alertas:
        texto += " Atenção: " + "; ".join(alertas) + "."
    r.update(classe=classe, cpa=cpa, cpa_pct=cpa_pct, ctr=ctr, texto=texto,
             gargalo=(gargalos[0].split(":")[0] if gargalos else None))
    return r


# ── Mensagem ──────────────────────────────────────────────────────────────────

def montar(resultados, erros, rotulo, rotulo_ant, modo):
    titulo = "Análise semanal food" if modo == "semanal" else "Análise mensal food"
    linhas = [f"*{titulo}: playbook GastroHub*",
              f"Período: {rotulo}, comparado com {rotulo_ant}",
              "Meta: custo por compra (CPA) de até 10% do ticket médio", ""]

    grupos = [("dentro", "Dentro da meta"), ("perto", "Perto da meta"), ("fora", "Fora da meta"), ("sem", "Sem veiculação")]
    for chave, nome in grupos:
        itens = [(n, d) for n, d in resultados if d["classe"] == chave]
        if chave in ("dentro", "perto", "fora"):
            itens.sort(key=lambda t: t[1].get("cpa_pct") or 999)
        if not itens:
            continue
        linhas.append(f"*{nome}*")
        for n, d in itens:
            linhas.append(f"{n}: {d['texto']}")
        linhas.append("")

    ativos = [d for _, d in resultados if not d.get("sem_dados") and d.get("ctr") is not None]
    if ativos and all(d["ctr"] < CTR_MIN for d in ativos):
        linhas.append("*Para toda a carteira*")
        linhas.append("Nenhum cliente bate o CTR de referência (2% a 5%). Criativos foodporn novos seguem como prioridade.")
        linhas.append("")

    fora = [(n, d) for n, d in resultados if d["classe"] == "fora" and not d.get("sem_dados")]
    fora.sort(key=lambda t: -(t[1].get("cpa_pct") or 999))
    prio = [n for n, _ in fora]
    if prio:
        linhas.append("*Prioridade*")
        for i, n in enumerate(prio, 1):
            g = next(d.get("gargalo") for nn, d in resultados if nn == n)
            linhas.append(f"{i}. {n}" + (f": {g}" if g else ""))
        linhas.append("")

    if erros:
        linhas.append("Sem acesso aos dados: " + ", ".join(erros) + ".")
    return "\n".join(linhas).strip()


def enviar(texto):
    url = f"{WPP_API_URL.rstrip('/')}/message/sendText/{WPP_INSTANCIA}"
    headers = {"apikey": WPP_API_KEY, "Content-Type": "application/json"}
    payload = {"number": GRUPO, "textMessage": {"text": texto}}
    r = requests.post(url, headers=headers, json=payload, timeout=30)
    log.info(f"WPP {r.status_code} {r.text[:150]}")
    r.raise_for_status()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--modo", choices=["semanal", "mensal"], default="semanal")
    args = ap.parse_args()

    if not META_TOKEN:
        log.error("META_TOKEN não definido.")
        sys.exit(1)

    (since, until), (a_since, a_until), rotulo, rotulo_ant = periodos(args.modo)
    log.info(f"Modo {args.modo}: {since} a {until} (anterior {a_since} a {a_until})")

    resultados, erros = [], []
    for c in contas_food():
        try:
            atual = insights(c["id"], since, until)
            ant = insights(c["id"], a_since, a_until)
            resultados.append((c["nome"], diagnosticar(atual, ant, args.modo)))
        except Exception as e:
            log.warning(f"{c['nome']}: {e}")
            erros.append(c["nome"])
        time.sleep(0.5)

    texto = montar(resultados, erros, rotulo, rotulo_ant, args.modo)
    print(texto)
    if DRY_RUN:
        log.info("DRY_RUN ativo: mensagem não enviada.")
        return
    if not WPP_API_KEY:
        log.error("WPP_API_KEY não definido.")
        sys.exit(1)
    enviar(texto)


if __name__ == "__main__":
    main()
