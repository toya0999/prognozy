"""Duży backtest: prognoza każdego meczu liczona tylko z danych sprzed tego dnia. Wynik -> bt.json.gz"""
import gzip, json, time, sys
import prognozy_pilka as P
LIGI = ["E0", "E1", "SP1", "I1", "D1", "F1", "N1", "P1", "B1", "T1", "SC0"]
SEZ = P.kody_sezonow(6)           # bieżący i 5 wstecz
OCENIANE = SEZ[:3]
KURSY = ["AvgH", "AvgD", "AvgA", "Avg>2.5", "Avg<2.5", "MaxH", "MaxD", "MaxA", "Max>2.5", "Max<2.5",
         "AvgCH", "AvgCD", "AvgCA", "AvgC>2.5", "AvgC<2.5", "MaxCH", "MaxCD", "MaxCA", "MaxC>2.5", "MaxC<2.5"]
nazwy, nidx, mecze = [], {}, []
for kod in LIGI:
    dane = {}
    for s in SEZ:
        for proba in range(3):
            try:
                dane[s] = P.pobierz_csv(f"https://www.football-data.co.uk/mmz4281/{s}/{kod}.csv"); break
            except Exception as e:
                time.sleep(3)
        time.sleep(0.5)
    t0 = time.time(); ile = 0
    for i, s in enumerate(SEZ[:3]):
        # te same wagi co na stronie: bieżący sezon 1.0, poprzedni WAGA_POP, starsze tylko do H2H
        pula = [(w, 1.0 if x == s else 0.4 if x == SEZ[i + 1] else 0.0) for x in SEZ[i:] for w in dane.get(x, [])]
        pula = [(w, g, P.data_meczu(w)) for w, g in pula if P.num(w, "FTHG") is not None]
        oc = sorted((w for w, g, d in pula if g == 1.0), key=P.data_meczu)
        ld = None
        for w in oc:
            d = P.data_meczu(w)
            if d != ld:
                L = P.Liga([(x, g) for x, g, dx in pula if dx < d], d, P.MODEL["polowa"]); ld = d
            h, a = w["HomeTeam"].strip(), w["AwayTeam"].strip()
            try:
                pr = L.prognoza(h, a, sedzia=(w.get("Referee") or "").strip() or None)
            except ZeroDivisionError:
                pr = None
            if not pr: continue
            kursy = {k: (v, "") for k, v in P.kursy_z_terminarza(w).items() if v}
            lm = (pr["lam_h"], pr["lam_a"])
            P.mieszaj_z_rynkiem(pr, kursy)
            t, _ = P.typy(pr)
            typ = []
            for n, p, kl, spec in t:
                tr = P.trafia(w, h, spec)
                if tr is None: continue
                if n not in nidx: nidx[n] = len(nazwy); nazwy.append([n, P.rynek_kat(spec), kl, list(spec)])
                typ.append([nidx[n], round(p * 1000), int(tr)])
            mecze.append({"l": kod, "s": s, "d": d.strftime("%Y-%m-%d"), "h": h, "a": a,
                          "r": [int(P.num(w, "FTHG")), int(P.num(w, "FTAG"))], "lm": [round(x, 3) for x in lm],
                          "lx": [round(pr["lam_h"], 3), round(pr["lam_a"], 3)],
                          "k": [P.num(w, k) for k in KURSY], "t": typ})
            ile += 1
    print(kod, {s: len(v) for s, v in dane.items()}, "ocenione", ile, round(time.time() - t0), "s", flush=True)
with gzip.open("bt.json.gz", "wt", encoding="utf-8") as f:
    json.dump({"kursy": KURSY, "nazwy": nazwy, "mecze": mecze}, f, ensure_ascii=False, separators=(",", ":"))
print("RAZEM", len(mecze))
