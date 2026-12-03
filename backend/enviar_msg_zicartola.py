#!/usr/bin/env python3
import os, requests

WPP_URL      = os.environ["WPP_API_URL"]
WPP_KEY      = os.environ["WPP_API_KEY"]
WPP_INSTANCIA = os.environ.get("WPP_INSTANCIA", "monaco")
GRUPO        = os.environ["GRUPO_OPERACOES"]

mensagem = """📊 Zicartola — Campanhas DEZ/26
(01/12 a 03/12 — 3 dias)

🟢 [CONVERSÃO] WPP Assinatura
Investido: R$ 41,96
Alcance: 1.852 | Cliques: 10
Conversas: 2 | Custo/conversa: R$ 20,98

🟢 [ENGAJAMENTO] Perfil IG
Investido: R$ 10,80
Alcance: 1.491 | Cliques: 31
CPM: R$ 6,35 | CTR: 1,76%

Total investido: R$ 52,76
Início de mês — números consolidam ao longo de dezembro."""

url = f"{WPP_URL}/message/sendText/{WPP_INSTANCIA}"
r = requests.post(url, headers={"apikey": WPP_KEY, "Content-Type": "application/json"},
                  json={"number": GRUPO, "textMessage": {"text": mensagem}}, timeout=15)
print(r.status_code, r.text[:200])
