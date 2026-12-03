#!/usr/bin/env python3
"""
Relatório de campanhas Zicartola - DEZ/26
Busca dados das campanhas ativas e gera JSON com métricas.
"""
import json, os, requests
from datetime import date

TOKEN = os.environ["META_TOKEN"]
ACCOUNT = "act_4506055552830172"
API = "v19.0"

# Período: 01/12/2026 até hoje
DATE_START = "2026-12-01"
DATE_END   = str(date.today())

def get(url):
    r = requests.get(url, timeout=20)
    return r.json()

# 1. Busca campanhas ativas
camps_url = (
    f"https://graph.facebook.com/{API}/{ACCOUNT}/campaigns"
    f"?fields=id,name,status,effective_status,objective"
    f"&effective_status=[\"ACTIVE\",\"PAUSED\"]"
    f"&limit=50&access_token={TOKEN}"
)
camps = get(camps_url).get("data", [])
print(f"Campanhas encontradas: {len(camps)}")
for c in camps:
    print(f"  {c['name']} [{c['effective_status']}]")

# 2. Busca insights de cada campanha
fields = "campaign_name,spend,impressions,reach,inline_link_clicks,actions,action_values,cpm,cpc,ctr"
results = []
for camp in camps:
    ins_url = (
        f"https://graph.facebook.com/{API}/{camp['id']}/insights"
        f"?fields={fields}"
        f"&time_range={{\"since\":\"{DATE_START}\",\"until\":\"{DATE_END}\"}}"
        f"&access_token={TOKEN}"
    )
    data = get(ins_url).get("data", [])
    if data:
        d = data[0]
        # Extrai ações relevantes
        actions = {a["action_type"]: a["value"] for a in d.get("actions", [])}
        action_vals = {a["action_type"]: a["value"] for a in d.get("action_values", [])}
        results.append({
            "campanha": camp["name"],
            "status": camp["effective_status"],
            "objetivo": camp.get("objective", ""),
            "investido": d.get("spend", "0"),
            "impressoes": d.get("impressions", "0"),
            "alcance": d.get("reach", "0"),
            "cliques": d.get("inline_link_clicks", "0"),
            "cpm": d.get("cpm", "0"),
            "cpc": d.get("cpc", "0"),
            "ctr": d.get("ctr", "0"),
            "conversas": actions.get("onsite_conversion.messaging_conversation_started_7d", "0"),
            "leads": actions.get("lead", "0"),
            "compras": actions.get("omni_purchase", actions.get("purchase", "0")),
            "valor_vendido": action_vals.get("omni_purchase", action_vals.get("purchase", "0")),
        })
    else:
        results.append({
            "campanha": camp["name"],
            "status": camp["effective_status"],
            "sem_dados": True
        })

print("\n=== RESULTADOS ===")
print(json.dumps(results, ensure_ascii=False, indent=2))
