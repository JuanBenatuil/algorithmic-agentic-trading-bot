"""
analizar_trades.py — Métricas de calidad de trading desde un export de Alpaca.

Uso:
    python scripts/analizar_trades.py <ruta_al_csv>

El CSV es el export de actividades/órdenes de Alpaca con columnas:
    Asset, Order Type, Side, Qty, Filled Qty, Avg. Fill Price,
    Total Amount, Status, Submitted At

Sirve para validar el efecto de las mejoras anti-churn: corre este script
sobre un export de varios días DESPUÉS de desplegar los cambios y compara
las métricas con la línea base de junio 2026 (impresa al final).

No requiere dependencias externas — solo la librería estándar.
"""

import argparse
import csv
import sys
from collections import defaultdict, deque
from datetime import datetime

# Evita UnicodeEncodeError con acentos en consolas Windows (cp1252).
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

# Línea base medida sobre 2026-06-02 .. 2026-06-26 (antes de las mejoras).
BASELINE = {
    "churn_pct": 46,
    "turnover": 8.8,
    "profit_factor": 1.02,
    "win_rate": 48.1,
    "trades_dia": 15.2,
}

# Heurística de "tech-hardware / semis" para medir concentración sectorial.
SEMIS = {
    "MU", "AMD", "SOXX", "KLAC", "LRCX", "AMAT", "AVGO", "TXN", "MCHP",
    "QCOM", "INTC", "NVDA", "ADI", "NET", "CRWD", "SMCI", "ASML", "TSM",
}


def cargar_trades(path: str) -> list[dict]:
    trades = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                qty = float(row["Filled Qty"])
            except (KeyError, ValueError, TypeError):
                continue
            try:
                trades.append({
                    "asset": row["Asset"].strip(),
                    "side": row["Side"].strip().lower(),
                    "qty": qty,
                    "price": float(row["Avg. Fill Price"]),
                    "amount": float(row["Total Amount"]),
                    "ts": datetime.strptime(row["Submitted At"].strip(), "%Y-%m-%d %H:%M:%S"),
                })
            except (KeyError, ValueError, TypeError):
                continue
    trades.sort(key=lambda t: t["ts"])
    return trades


def round_trips_fifo(trades: list[dict]) -> list[dict]:
    """Empareja compras y ventas por activo (FIFO) y devuelve los round-trips cerrados."""
    lots: dict[str, deque] = defaultdict(deque)
    rts = []
    for t in trades:
        a = t["asset"]
        if t["side"] == "buy":
            lots[a].append([t["qty"], t["price"], t["ts"]])
        else:
            q = t["qty"]
            while q > 1e-9 and lots[a]:
                lot = lots[a][0]
                take = min(q, lot[0])
                rts.append({
                    "asset": a,
                    "pnl": take * (t["price"] - lot[1]),
                    "hold_h": (t["ts"] - lot[2]).total_seconds() / 3600.0,
                })
                lot[0] -= take
                q -= take
                if lot[0] <= 1e-9:
                    lots[a].popleft()
    return rts


def churn_intradia(trades: list[dict]) -> tuple[int, float]:
    """Cuenta eventos (símbolo+día con compra Y venta) y el $ rotado en ellos."""
    por_dia = defaultdict(lambda: {"buy": 0.0, "sell": 0.0})
    for t in trades:
        por_dia[(t["ts"].date(), t["asset"])][t["side"]] += t["amount"]
    eventos = [v for v in por_dia.values() if v["buy"] > 0 and v["sell"] > 0]
    monto = sum(min(v["buy"], v["sell"]) for v in eventos)
    return len(eventos), monto


def main() -> None:
    ap = argparse.ArgumentParser(description="Métricas de trading desde export de Alpaca.")
    ap.add_argument("csv", help="Ruta al CSV exportado de Alpaca.")
    args = ap.parse_args()

    trades = cargar_trades(args.csv)
    if not trades:
        print("No se encontraron trades válidos en el CSV.")
        return

    dias = (trades[-1]["ts"] - trades[0]["ts"]).days + 1
    total_buy = sum(t["amount"] for t in trades if t["side"] == "buy")
    total_sell = sum(t["amount"] for t in trades if t["side"] == "sell")
    n_buy = sum(1 for t in trades if t["side"] == "buy")

    rts = round_trips_fifo(trades)
    wins = [r for r in rts if r["pnl"] > 0]
    losses = [r for r in rts if r["pnl"] < 0]
    gw = sum(r["pnl"] for r in wins)
    gl = -sum(r["pnl"] for r in losses)
    pf = (gw / gl) if gl else float("inf")
    win_rate = (100 * len(wins) / len(rts)) if rts else 0.0

    n_churn, monto_churn = churn_intradia(trades)
    churn_pct = (100 * monto_churn / total_buy) if total_buy else 0.0

    semis_buy = sum(t["amount"] for t in trades if t["side"] == "buy" and t["asset"] in SEMIS)
    semis_pct = (100 * semis_buy / total_buy) if total_buy else 0.0

    cuenta_aprox = total_buy / BASELINE["turnover"] if total_buy else 430.0  # solo referencia
    turnover = total_buy / max(cuenta_aprox, 1)

    print("=" * 60)
    print(f"  Rango: {trades[0]['ts'].date()} .. {trades[-1]['ts'].date()}  ({dias} días)")
    print(f"  Trades: {len(trades)}  ({n_buy} compras)  | {len(trades)/dias:.1f}/día")
    print("=" * 60)
    print(f"  Profit factor   : {pf:.2f}        (base jun: {BASELINE['profit_factor']})")
    print(f"  Win rate        : {win_rate:.1f}%      (base jun: {BASELINE['win_rate']}%)")
    print(f"  Round-trips     : {len(rts)}")
    print(f"  Churn intradía  : {churn_pct:.0f}%  ({n_churn} eventos)  (base jun: {BASELINE['churn_pct']}%)  <-- debe BAJAR")
    print(f"  Concentr. semis : {semis_pct:.0f}%        (base jun: 51%)")
    if rts:
        print(f"  Hold medio (h)  : {sum(r['hold_h'] for r in rts)/len(rts):.1f}")

    print("\n  Lectura: si la Fase 1 funciona, el churn intradía debería caer")
    print("  bastante por debajo del 46% de junio. El profit factor NO mejora")
    print("  solo con esto — eso depende de la Fase 3 (backtester + estrategia).")


if __name__ == "__main__":
    main()
