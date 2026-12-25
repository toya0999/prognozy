#!/usr/bin/env python3
"""
Prognozy piłkarskie: bramki, kartki, rożne -> najbardziej prawdopodobne typy.
Dane: football-data.co.uk (darmowe, BEZ klucza).

Użycie:
  python prognozy_pilka.py                      # top 10 lig, najbliższe mecze
  python prognozy_pilka.py --ligi E0,SP1,D1     # wybrane ligi
  python prognozy_pilka.py --min-proc 70        # tylko typy >= 70%
  python prognozy_pilka.py --csv prognozy.csv   # zapis do Excela
  python prognozy_pilka.py --html prognozy.html # strona z typami + forma + H2H
  python prognozy_pilka.py --mecz E0 "Arsenal" "Chelsea"   # jeden mecz

Kody lig: E0 Premier League, E1 Championship, SP1 LaLiga, I1 Serie A,
D1 Bundesliga, F1 Ligue 1, N1 Eredivisie, P1 Portugalia, T1 Turcja,
B1 Belgia, SC0 Szkocja, G1 Grecja.

Jak liczy:
  * Bramki: model Poissona (siła ataku i obrony u siebie/na wyjeździe).
  * Kartki i rożne: średnie drużyn (u siebie/na wyjeździe) + rozkład Poissona.
  * Bieżący sezon waży 1.0, poprzedni 0.4 (mniej losowości na starcie sezonu).
  * H2H: bezpośrednie mecze z 5 ostatnich sezonów korygują gole/kartki/rożne
    (maks. 30% wpływu, im więcej meczów H2H, tym większy).
  * Jeśli plik terminarza ma kursy bukmacherów, pokazuje VALUE (nasze % x kurs > 1.05).

To statystyka, nie pewniak: kontuzje, składy i motywacja nie są w modelu.
"""
import argparse
import json
import csv
import os
import io
import math
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

BASE = "https://www.football-data.co.uk"
STAN_DANYCH = {}   # co się pobrało - pokazywane w zakładce "Stan danych"
LOG = []


def print(*args, **kw):       # zapisuje komunikaty, żeby pokazać problemy na stronie
    import builtins
    LOG.append(" ".join(str(x) for x in args))
    builtins.print(*args, **kw)
DOMYSLNE_LIGI = "E0,E1,SP1,I1,D1,F1,N1,P1,B1,T1,SC0,POL,ARG,BRA,LM,LE,LK,FAC,EFL,CIT,DFB,CDR,CDF"
NOWE_LIGI = {"ARG": "Argentina", "BRA": "Brazil", "POL": "Poland", "AUT": "Austria", "DNK": "Denmark",
             "SWZ": "Switzerland", "NOR": "Norway", "SWE": "Sweden", "ROU": "Romania"}           # pliki /new/ (bez kartek i rożnych)
PUCHARY = {"LM": "champions-league", "LE": "europa-league", "LK": "conference-league",
           # krajowe puchary: terminarz z ESPN (fixturedownload ich nie ma)
           "FAC": None, "EFL": None, "CIT": None, "DFB": None, "CDR": None, "CDF": None}
PUCHARY_KRAJOWE = {"FAC", "EFL", "CIT", "DFB", "CDR", "CDF"}
# zapasowy terminarz lig z fixturedownload.com (cały sezon rozpisany z góry)
TERMINARZ_FD = {"E0": "epl", "E1": "championship", "SP1": "la-liga", "I1": "serie-a", "D1": "bundesliga",
                "F1": "ligue-1", "N1": "eredivisie", "P1": "primeira-liga", "T1": "super-lig",
                "SC0": "scottish-premiership"}
LIGI_DLA_PUCHAROW = ["E0", "E1", "SP1", "I1", "D1", "F1", "N1", "P1", "B1", "T1", "SC0", "G1", "POL",
                     "AUT", "DNK", "SWZ", "NOR", "SWE", "ROU"]
# przybliżona siła lig (do meczów pucharowych między ligami)
SILA = {"E0": 1.0, "SP1": 0.93, "I1": 0.92, "D1": 0.92, "F1": 0.88, "P1": 0.80, "N1": 0.80,
        "E1": 0.74, "B1": 0.76, "T1": 0.76, "SC0": 0.68, "G1": 0.70, "ARG": 0.72, "BRA": 0.76, "POL": 0.66,
        "AUT": 0.70, "DNK": 0.68, "SWZ": 0.68, "NOR": 0.64, "SWE": 0.62, "ROU": 0.60}
SILA_POTEGA = 2.0
# Ustawienia modelu (nadpisywane parametrami). "stary" model = bez ulepszeń, do porównania w backteście.
MODEL = {"polowa": 120, "rho": -0.08, "waga_modelu": 0.5, "sedzia": True, "kalibracja": True}
MODEL_STARY = {"polowa": None, "rho": 0.0, "waga_modelu": 1.0, "sedzia": False, "kalibracja": False}
KALIBRACJA = {}   # kategoria rynku -> [(średnia prognoza, faktycznie weszło), ...]   # jak mocno różnica siły lig wpływa na gole w pucharach
NAZWY = {"E0": "Premier League", "E1": "Championship", "SP1": "LaLiga", "I1": "Serie A",
         "D1": "Bundesliga", "F1": "Ligue 1", "N1": "Eredivisie", "P1": "Portugalia",
         "T1": "Turcja", "B1": "Belgia", "SC0": "Szkocja", "G1": "Grecja",
         "ARG": "Argentyna", "BRA": "Brazylia", "POL": "Ekstraklasa", "AUT": "Austria", "DNK": "Dania", "SWZ": "Szwajcaria",
         "NOR": "Norwegia", "SWE": "Szwecja", "ROU": "Rumunia", "LM": "Liga Mistrzów", "LE": "Liga Europy",
         "LK": "Liga Konferencji", "FAC": "Puchar Anglii (FA Cup)", "EFL": "Puchar Ligi (Carabao)",
         "CIT": "Puchar Włoch", "DFB": "Puchar Niemiec", "CDR": "Puchar Hiszpanii", "CDF": "Puchar Francji"}


# ---------- pobieranie ----------
def pobierz_csv(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        tekst = r.read().decode("utf-8-sig", errors="replace")
    return [w for w in csv.DictReader(io.StringIO(tekst)) if w.get("HomeTeam")]


def kody_sezonow(ile=5, dzis=None):
    """Kody sezonów od bieżącego wstecz, np. ['2627','2526',...]."""
    d = dzis or date.today()
    start = d.year if d.month >= 7 else d.year - 1
    return [f"{(start - i) % 100:02d}{(start - i + 1) % 100:02d}" for i in range(ile)]


def data_meczu(w):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(w.get("Date", ""), fmt)
        except ValueError:
            pass
    return datetime(1900, 1, 1)


KOLUMNY = {"rozne": ("HC", "AC"), "strzaly": ("HS", "AS"), "celne": ("HST", "AST"), "faule": ("HF", "AF"),
           "kartki": (("HY", "HR"), ("AY", "AR")), "gole": ("FTHG", "FTAG")}


def wart_strona(w, co, gosp):
    kol = KOLUMNY[co][0 if gosp else 1]
    if co == "kartki":
        y, r = num(w, kol[0]), num(w, kol[1])
        return None if y is None else y + (r or 0)
    return num(w, kol)


def wart_druz(w, druz, co):
    """Statystyka danej drużyny w meczu w (niezależnie, czy grała u siebie)."""
    return wart_strona(w, co, w["HomeTeam"].strip() == druz)


def wart_mecz(w, co):
    a, b = wart_strona(w, co, True), wart_strona(w, co, False)
    return None if a is None or b is None else a + b


def num(w, k):
    try:
        return float(w[k])
    except (KeyError, TypeError, ValueError):
        return None


# ---------- formaty danych ----------
def z_nowego_formatu(w, fixtures=False):
    """Pliki /new/ (Argentyna, Brazylia): Home/Away/HG/AG -> format główny."""
    h, g = (w.get("Home") or "").strip(), (w.get("Away") or "").strip()
    if not h or not g:
        return None
    n = dict(w)
    n.update({"HomeTeam": h, "AwayTeam": g, "FTHG": w.get("HG", ""), "FTAG": w.get("AG", "")})
    if not fixtures and (num(n, "FTHG") is None or num(n, "FTAG") is None):
        return None
    return n


def godzina_uk_na_pl(w):
    """Godziny football-data są czasu brytyjskiego; PL = UK + 1 h."""
    w = dict(w)
    try:
        d = datetime.strptime(f'{w["Date"]} {w["Time"]}', "%d/%m/%Y %H:%M") + timedelta(hours=1)
        w["Date"], w["Time"] = d.strftime("%d/%m/%Y"), d.strftime("%H:%M")
    except (KeyError, ValueError):
        try:
            w["Date"] = datetime.strptime(w.get("Date", ""), "%d/%m/%y").strftime("%d/%m/%Y")
        except ValueError:
            pass
    return w


def terminarz_espn(slug, kod, dni):
    """Najbliższe mecze z ESPN (krajowe puchary). Jedno zapytanie na dzień."""
    out = []
    for i in range(dni + 1):
        d = date.today() + timedelta(days=i)
        try:
            j, _ = pobierz_json(f"{ESPN}/{slug}/scoreboard?dates={d:%Y%m%d}")
        except Exception as e:
            print(f"  {NAZWY.get(kod, kod)}: nie pobrano terminarza z ESPN ({e})")
            break
        for e in j.get("events", []):
            st = ((e.get("status") or {}).get("type") or {})
            if st.get("completed") or st.get("state") not in (None, "pre"):
                continue
            c = {x.get("homeAway"): (x.get("team") or {}).get("displayName", "")
                 for x in (e.get("competitions") or [{}])[0].get("competitors", [])}
            if not c.get("home") or not c.get("away") or "TBD" in c["home"] + c["away"]:
                continue
            try:
                dt = datetime.strptime(e["date"][:16], "%Y-%m-%dT%H:%M")
            except (KeyError, ValueError):
                continue
            lok = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
            out.append({"Div": kod, "Date": lok.strftime("%d/%m/%Y"), "Time": lok.strftime("%H:%M"),
                        "HomeTeam": c["home"], "AwayTeam": c["away"]})
    return out


SPECJALNE = {}
SPADEK = {"E0": 3, "E1": 3, "SP1": 3, "I1": 3, "D1": 2, "F1": 2, "N1": 2, "P1": 2, "T1": 3, "SC0": 1}


def symuluj_sezon(kod, liga, mecze, pozostale, n=5000):
    """Symulacja reszty sezonu (model Poissona dla każdego meczu): szanse na mistrza, top 4 i spadek."""
    import bisect
    import random
    dzis = date.today()
    start = date(dzis.year if dzis.month >= 7 else dzis.year - 1, 7, 1)
    tab = {}
    for w, _ in mecze:
        if data_meczu(w).date() < start:
            continue
        gh, ga = num(w, "FTHG"), num(w, "FTAG")
        if gh is None or ga is None:
            continue
        for d, gz, gs in ((w["HomeTeam"].strip(), gh, ga), (w["AwayTeam"].strip(), ga, gh)):
            t = tab.setdefault(d, [0, 0, 0, 0])          # punkty, mecze, gole zdobyte, stracone
            t[0] += 3 if gz > gs else 1 if gz == gs else 0
            t[1] += 1
            t[2] += gz
            t[3] += gs
    if len(tab) < 10 or not pozostale:
        return None
    sr_h, sr_a = liga.sr_ligi("gz_h") or 1.4, liga.sr_ligi("gs_h") or 1.1
    rozklady = []
    for h, a in pozostale:
        if h not in tab or a not in tab:
            continue
        pr = liga.prognoza(h, a)
        lh, la = (pr["lam_h"], pr["lam_a"]) if pr else (sr_h, sr_a)
        def kum(lam):
            c, acc = [], 0.0
            for k in range(10):
                acc += pois(k, lam)
                c.append(acc)
            return c
        rozklady.append((h, a, kum(lh), kum(la)))
    druz = list(tab)
    zostalo = {}
    for h, a, _, _ in rozklady:
        zostalo[h] = zostalo.get(h, 0) + 1
        zostalo[a] = zostalo.get(a, 0) + 1
    max_mecze = {"SC0": 38}.get(kod, 2 * (len(druz) - 1))
    zle = [d for d in druz if tab[d][1] + zostalo.get(d, 0) > max_mecze + 1]
    if zle:
        print(f"  {NAZWY.get(kod, kod)}: symulacja pominięta - terminarz się nie zgadza ({', '.join(zle[:3])})")
        return None
    ile = {d: [0, 0, 0, 0.0] for d in druz}             # mistrz, top4, spadek, suma punktów
    spad = SPADEK.get(kod, 3)
    rnd = random.Random(7)
    for _ in range(n):
        pkt = {d: tab[d][0] for d in druz}
        bil = {d: tab[d][2] - tab[d][3] for d in druz}
        gz = {d: tab[d][2] for d in druz}
        for h, a, ch, ca in rozklady:
            x, y = bisect.bisect(ch, rnd.random()), bisect.bisect(ca, rnd.random())
            if x > y:
                pkt[h] += 3
            elif x == y:
                pkt[h] += 1
                pkt[a] += 1
            else:
                pkt[a] += 3
            bil[h] += x - y
            bil[a] += y - x
            gz[h] += x
            gz[a] += y
        kol = sorted(druz, key=lambda d: (pkt[d], bil[d], gz[d], rnd.random()), reverse=True)
        ile[kol[0]][0] += 1
        for d in kol[:4]:
            ile[d][1] += 1
        for d in kol[-spad:]:
            ile[d][2] += 1
        for d in druz:
            ile[d][3] += pkt[d]
    wiersze = []
    for d in sorted(druz, key=lambda d: (tab[d][0], tab[d][2] - tab[d][3], tab[d][2]), reverse=True):
        wiersze.append([d, tab[d][0], tab[d][1], tab[d][2] - tab[d][3], round(ile[d][3] / n, 1),
                        round(ile[d][0] / n * 100, 1), round(ile[d][1] / n * 100, 1), round(ile[d][2] / n * 100, 1)])
    return {"liga": NAZWY.get(kod, kod), "spadek": spad, "pozostalo": len(rozklady), "sym": n, "tab": wiersze}


def terminarz_pucharu(laduj_tekst, slug, kod):
    """Terminarz z fixturedownload.com (czas UTC -> lokalny)."""
    wynik = []
    t = laduj_tekst(f"https://fixturedownload.com/feed/json/{slug}", f"{slug}.json")
    if t and t.lstrip().startswith("["):
        import json
        for m in json.loads(t):
            if m.get("HomeTeamScore") is not None:
                continue
            try:
                d = datetime.strptime(m["DateUtc"].replace("Z", "").strip()[:16], "%Y-%m-%d %H:%M")
            except (KeyError, ValueError):
                continue
            wynik.append((d, m.get("HomeTeam", ""), m.get("AwayTeam", "")))
    else:
        t = laduj_tekst(f"https://fixturedownload.com/download/csv/{slug}", f"{slug}.csv")
        for m in csv.DictReader(io.StringIO(t or "")):
            if (m.get("Result") or "").strip():
                continue
            try:
                d = datetime.strptime(m["Date"].strip(), "%d/%m/%Y %H:%M")
            except (KeyError, ValueError):
                continue
            wynik.append((d, m.get("Home Team", ""), m.get("Away Team", "")))
    out = []
    for d, h, g in wynik:
        if not h or not g or "TBD" in h or "TBD" in g or "Winner" in h:
            continue
        lok = d.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        out.append({"Div": kod, "Date": lok.strftime("%d/%m/%Y"), "Time": lok.strftime("%H:%M"),
                    "HomeTeam": h, "AwayTeam": g})
    return out


# ---------- dopasowanie nazw drużyn (puchary) ----------
ALIASY = {
    "espanyol barcelona": "espanol", "rcd espanyol": "espanol", "espanyol": "espanol",
    "espanyol de barcelona": "espanol", "r racing": "santander", "racing santander": "santander",
    "deportivo la coruna": "la coruna", "deportivo": "la coruna", "havre athletic": "le havre", "le havre": "le havre",
    "stade brestois 29": "brest", "stade brestois": "brest",
    "manchester city": "man city", "manchester united": "man united", "manchester utd": "man united",
    "paris saint germain": "paris sg", "psg": "paris sg",
    "bayern munchen": "bayern munich", "bayern": "bayern munich",
    "borussia dortmund": "dortmund", "bayer 04 leverkusen": "leverkusen", "bayer leverkusen": "leverkusen",
    "internazionale": "inter", "inter milan": "inter", "atletico de madrid": "ath madrid",
    "atletico madrid": "ath madrid", "athletic": "ath bilbao", "athletic bilbao": "ath bilbao",
    "real betis": "betis", "real sociedad": "sociedad", "sporting": "sp lisbon",
    "sporting lisbon": "sp lisbon", "braga": "sp braga", "psv": "psv eindhoven",
    "eintracht frankfurt": "ein frankfurt", "frankfurt": "ein frankfurt", "leipzig": "rb leipzig",
    "nottingham forest": "nott m forest", "tottenham hotspur": "tottenham", "spurs": "tottenham",
    "newcastle united": "newcastle", "west ham united": "west ham", "wolverhampton": "wolves",
    "olympique de marseille": "marseille", "olympique lyonnais": "lyon", "stade rennais": "rennes",
    "union saint gilloise": "st gilloise", "union sg": "st gilloise", "fenerbahce": "fenerbahce",
    "olympiakos": "olympiakos", "olympiacos": "olympiakos", "paok": "paok", "celta vigo": "celta",
    "gladbach": "m gladbach", "borussia monchengladbach": "m gladbach", "mainz 05": "mainz",
    "red bull salzburg": "salzburg", "rb salzburg": "salzburg", "rapid wien": "rapid vienna",
    "kobenhavn": "copenhagen", "fc copenhagen": "copenhagen", "bodo glimt": "bodo glimt",
    "wolverhampton wanderers": "wolves", "queens park rangers": "qpr", "sheffield wednesday": "sheffield weds",
    "west bromwich albion": "west brom", "brighton and hove albion": "brighton", "brighton hove albion": "brighton",
    "espanyol": "espanol", "athletic club": "ath bilbao", "deportivo alaves": "alaves",
    "legia warsaw": "legia", "legia warszawa": "legia", "lech poznan": "lech", "rakow czestochowa": "rakow",
    "jagiellonia bialystok": "jagiellonia", "pogon szczecin": "pogon", "gornik zabrze": "gornik",
    "az": "az alkmaar", "istanbul basaksehir": "buyuksehyr", "basaksehir": "buyuksehyr",
    "fatih karagumruk": "karagumruk", "kasimpasa": "kasimpasa", "caykur rizespor": "rizespor",
    "gaziantep": "gaziantep", "goztepe": "goztepe", "corum": "corum", "eyupspor": "eyupspor",
    "samsunspor": "samsunspor", "kocaelispor": "kocaelispor", "genclerbirligi": "genclerbirligi", "twente": "twente", "utrecht": "utrecht", "genk": "genk",
}
_SMIECI = {"fc", "cf", "ac", "as", "sc", "sl", "ssc", "ss", "afc", "rc", "losc", "ogc", "krc", "kaa",
           "rsc", "vfb", "vfl", "tsg", "sv", "1907", "1909", "1899", "cp", "sk", "fk", "nk", "gnk", "rcd", "cd",
           "ud", "sd", "acf", "bk", "if", "aik", "ca", "us", "osc", "kv", "kvc", "kas", "royal", "club"}


def normalizuj(nazwa):
    import unicodedata
    t = unicodedata.normalize("NFKD", nazwa).encode("ascii", "ignore").decode().lower()
    t = "".join(c if c.isalnum() else " " for c in t)
    slowa = [x for x in t.split() if x not in _SMIECI]
    t = " ".join(slowa) or t.strip()
    return ALIASY.get(t, t)


def znajdz(nazwa, indeks):
    import difflib
    n = normalizuj(nazwa)
    if n in indeks:
        return n
    for k in indeks:                      # jedna nazwa zawiera drugą
        if len(k) >= 4 and (k in n.split() or n in k.split() or k == n.replace(" ", "")):
            return k
    m = difflib.get_close_matches(n, list(indeks), n=1, cutoff=0.78)
    return m[0] if m else None


# ---------- statystyki ----------
class Liga:
    def __init__(self, mecze_wagi, ref=None, polowa=None):
        # mecze_wagi: lista (wiersz, waga); ref+polowa: starsze mecze ważą mniej (waga /2 co `polowa` dni)
        self.dom, self.wyj = {}, {}  # druzyna -> dict sum
        self.suma = {"w": 0}
        self.sedz = {}       # sędzia -> [suma kartek, waga]
        self.wszystkie = []  # do H2H
        for w, waga in mecze_wagi:
            fthg, ftag = num(w, "FTHG"), num(w, "FTAG")
            if fthg is None or ftag is None:
                continue
            h, a = w["HomeTeam"].strip(), w["AwayTeam"].strip()
            self.wszystkie.append(w)
            if waga <= 0:
                continue
            if polowa and ref:
                wiek = max(0, (ref - data_meczu(w)).days)
                waga *= 0.5 ** (wiek / polowa)
            kart_h = sum(x for x in (num(w, "HY"), num(w, "HR")) if x is not None)
            kart_a = sum(x for x in (num(w, "AY"), num(w, "AR")) if x is not None)
            ma_kartki = num(w, "HY") is not None
            hc, ac = num(w, "HC"), num(w, "AC")
            sedzia = (w.get("Referee") or "").strip()
            if sedzia and ma_kartki:
                sd = self.sedz.setdefault(sedzia, [0.0, 0.0])
                sd[0] += (kart_h + kart_a) * waga
                sd[1] += waga
            rek = {"gz_h": fthg, "gs_h": ftag, "k_h": kart_h if ma_kartki else None,
                   "k_a": kart_a if ma_kartki else None, "r_h": hc, "r_a": ac,
                   "s_h": num(w, "HS"), "s_a": num(w, "AS"), "c_h": num(w, "HST"), "c_a": num(w, "AST"),
                   "f_h": num(w, "HF"), "f_a": num(w, "AF"),
                   "ma_k": ma_kartki}
            for slownik, druz in ((self.dom, h), (self.wyj, a)):
                s = slownik.setdefault(druz, {})
                s["w"] = s.get("w", 0) + waga
                s["mecze"] = s.get("mecze", 0) + 1
                for k, v in rek.items():
                    if k == "ma_k" or v is None:
                        continue
                    s[k] = s.get(k, 0) + v * waga
                    s["n_" + k] = s.get("n_" + k, 0) + waga
            for k, v in rek.items():
                if k == "ma_k" or v is None:
                    continue
                self.suma[k] = self.suma.get(k, 0) + v * waga
                self.suma["n_" + k] = self.suma.get("n_" + k, 0) + waga
            self.suma["w"] += waga

    def sr_ligi(self, k):
        n = self.suma.get("n_" + k, 0)
        return self.suma[k] / n if n else None

    @staticmethod
    def sr(s, k):
        n = s.get("n_" + k, 0) if s else 0
        return s[k] / n if n else None

    def prognoza(self, h, a, liga_g=None, sila_h=1.0, sila_g=1.0, sedzia=None):
        """liga_g: liga gościa (mecze pucharowe); sila_*: siła lig."""
        if liga_g is self:
            liga_g = None          # puchar, ale obie drużyny z tej samej ligi -> zwykły model + H2H
        lg = liga_g or self
        sh, sa = self.dom.get(h), lg.wyj.get(a)
        if not sh or not sa or sh.get("mecze", 0) < 3 or sa.get("mecze", 0) < 3:
            return None
        L1h, L1a = self.sr_ligi("gz_h"), self.sr_ligi("gs_h")
        L2h, L2a = lg.sr_ligi("gz_h"), lg.sr_ligi("gs_h")
        K = 4.0   # "wirtualne" mecze ze średnią ligi: mniej przesady przy małej liczbie meczów (beniaminki)

        def srs(st, key, srednia):
            n = st.get("n_" + key, 0)
            return (st.get(key, 0) + srednia * K) / (n + K) if srednia is not None else self.sr(st, key)
        atk_h = srs(sh, "gz_h", L1h) / L1h
        obr_h = srs(sh, "gs_h", L1a) / L1a
        atk_a = srs(sa, "gs_h", L2a) / L2a   # gole strzelone przez gościa
        obr_a = srs(sa, "gz_h", L2h) / L2h   # gole stracone przez gościa
        ratio = (sila_h / sila_g) ** SILA_POTEGA
        lam_h = atk_h * obr_a * (L1h + L2h) / 2 * ratio
        lam_a = atk_a * obr_h * (L1a + L2a) / 2 / ratio
        wynik = {"lam_h": lam_h, "lam_a": lam_a}

        # kartki/rożne każdej drużyny: (jej średnia + ile pozwala rywal) / 2
        def ocz(k_dom, k_wyj):
            if None in (self.sr(sh, k_dom), self.sr(sa, k_dom), self.sr(sh, k_wyj), self.sr(sa, k_wyj)):
                return None, None
            a1, a2 = srs(sh, k_dom, self.sr_ligi(k_dom)), srs(sa, k_dom, lg.sr_ligi(k_dom))
            b1, b2 = srs(sh, k_wyj, self.sr_ligi(k_wyj)), srs(sa, k_wyj, lg.sr_ligi(k_wyj))
            return (a1 + a2) / 2, (b1 + b2) / 2
        wynik["kartki_h"], wynik["kartki_a"] = ocz("k_h", "k_a")
        wynik["rozne_h"], wynik["rozne_a"] = ocz("r_h", "r_a")
        wynik["strzaly_h"], wynik["strzaly_a"] = ocz("s_h", "s_a")
        wynik["celne_h"], wynik["celne_a"] = ocz("c_h", "c_a")
        wynik["faule_h"], wynik["faule_a"] = ocz("f_h", "f_a")
        wynik["faule"] = wynik["faule_h"] + wynik["faule_a"] if wynik["faule_h"] is not None else None
        wynik["kartki"] = wynik["kartki_h"] + wynik["kartki_a"] if wynik["kartki_h"] is not None else None
        wynik["rozne"] = wynik["rozne_h"] + wynik["rozne_a"] if wynik["rozne_h"] is not None else None
        if sedzia and MODEL["sedzia"] and sedzia in self.sedz and wynik["kartki"]:
            s_k, n_k = self.sedz[sedzia]
            Lk = (self.sr_ligi("k_h") or 0) + (self.sr_ligi("k_a") or 0)
            if Lk:
                f = min(1.5, max(0.67, ((s_k + Lk * 5) / (n_k + 5)) / Lk))
                for k in ("kartki_h", "kartki_a"):
                    wynik[k] *= f
                wynik["kartki"] *= f
                wynik["sedzia"] = (sedzia, f)
        if liga_g:
            # puchary: strzały i rożne też zależą od siły lig (łagodniej niż gole)
            # strzały i celne tak mocno jak gole (słabszy rywal z silniejszej ligi strzela dużo mniej),
            # rożne łagodniej
            for co, pot in (("strzaly", SILA_POTEGA), ("celne", SILA_POTEGA), ("rozne", SILA_POTEGA / 2)):
                r_s = (sila_h / sila_g) ** pot
                if wynik.get(co + "_h") is not None:
                    wynik[co + "_h"] *= r_s
                    wynik[co + "_a"] /= r_s
            if wynik.get("rozne_h") is not None:
                wynik["rozne"] = wynik["rozne_h"] + wynik["rozne_a"]
            wynik["h2h"] = []
            return wynik

        # ---- H2H ----
        h2h = [w for w in self.wszystkie
               if {w["HomeTeam"].strip(), w["AwayTeam"].strip()} == {h, a}]
        h2h.sort(key=data_meczu, reverse=True)
        wynik["h2h"] = h2h
        n = len(h2h)
        if n:
            wh = 0.3 * min(n, 6) / 6
            gole = [num(w, "FTHG") + num(w, "FTAG") for w in h2h]
            sr_g = sum(gole) / n
            model_g = lam_h + lam_a
            f = (1 - wh) + wh * (sr_g / model_g) if model_g else 1
            wynik["lam_h"], wynik["lam_a"] = lam_h * f, lam_a * f
            # statystyki każdej drużyny z H2H osobno (np. rożne Arsenalu w meczach z Liverpoolem)
            sr_h2h = {}
            for co in ("kartki", "rozne", "strzaly", "celne", "faule"):
                for druz, kl in ((h, co + "_h"), (a, co + "_a")):
                    v = [x for x in (wart_druz(w, druz, co) for w in h2h) if x is not None]
                    if v and wynik.get(kl) is not None:
                        sr_h2h[kl] = sum(v) / len(v)
                        wynik[kl] = (1 - wh) * wynik[kl] + wh * sr_h2h[kl]
            for co in ("kartki", "rozne", "faule"):
                if wynik.get(co + "_h") is not None:
                    wynik[co] = wynik[co + "_h"] + wynik[co + "_a"]
            kart = [x for x in (wart_mecz(w, "kartki") for w in h2h) if x is not None]
            rz = [x for x in (wart_mecz(w, "rozne") for w in h2h) if x is not None]
            wyg = sum(1 for w in h2h if (w["HomeTeam"].strip() == h and num(w,"FTHG") > num(w,"FTAG"))
                      or (w["AwayTeam"].strip() == h and num(w, "FTAG") > num(w, "FTHG")))
            rem = sum(1 for w in h2h if num(w, "FTHG") == num(w, "FTAG"))
            btts = sum(1 for w in h2h if num(w, "FTHG") > 0 and num(w, "FTAG") > 0)
            wynik["h2h_txt"] = (f"   H2H ({n} meczów): {h} {wyg}W-{rem}R-{n-wyg-rem}P | śr. goli {sr_g:.1f}"
                                f" | obie strzeliły {btts}/{n}"
                                + (f" | śr. kartek {sum(kart)/len(kart):.1f}" if kart else "")
                                + (f" | śr. rożnych {sum(rz)/len(rz):.1f}" if rz else "")
                                + "\n   Ostatnie: " + ", ".join(
                                    f'{w["HomeTeam"].strip()} {int(num(w,"FTHG"))}:{int(num(w,"FTAG"))} {w["AwayTeam"].strip()}'
                                    for w in h2h[:5]))
        return wynik


# ---------- prawdopodobieństwa ----------
def pois(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def p_powyzej(linia, lam):
    return 1 - sum(pois(k, lam) for k in range(int(math.floor(linia)) + 1))


def typy(pr):
    lh, la = pr["lam_h"], pr["lam_a"]
    M = 10
    macierz = [[pois(i, lh) * pois(j, la) for j in range(M)] for i in range(M)]
    rho = MODEL["rho"]
    if rho:   # poprawka Dixona-Colesa: 0:0, 1:0, 0:1, 1:1 (prosty Poisson zaniża remisy)
        macierz[0][0] *= 1 - lh * la * rho
        macierz[0][1] *= 1 + lh * rho
        macierz[1][0] *= 1 + la * rho
        macierz[1][1] *= 1 - rho
        suma = sum(map(sum, macierz))
        macierz = [[v / suma for v in r] for r in macierz]
    p1 = sum(macierz[i][j] for i in range(M) for j in range(M) if i > j)
    px = sum(macierz[i][i] for i in range(M))
    p2 = 1 - p1 - px
    btts = sum(macierz[i][j] for i in range(1, M) for j in range(1, M))
    lt = lh + la
    t = [
        ("1 (gospodarz)", p1, "H", ("res", "W")), ("X (remis)", px, "D", ("res", "D")),
        ("2 (gość)", p2, "A", ("res", "L")),
        ("1X", p1 + px, None, ("res", "WD")), ("X2", px + p2, None, ("res", "DL")),
        ("12", p1 + p2, None, ("res", "WL")),
        ("Obie strzelą: TAK", btts, None, ("btts", True)), ("Obie strzelą: NIE", 1 - btts, None, ("btts", False)),
    ]
    for linia in (0.5, 1.5, 2.5, 3.5):
        po = p_powyzej(linia, lt)
        t += [(f"Gole powyżej {linia}", po, f">{linia:g}", ("gole", ">", linia)),
              (f"Gole poniżej {linia}", 1 - po, f"<{linia:g}", ("gole", "<", linia))]
    if pr.get("kartki"):
        for linia in (2.5, 3.5, 4.5, 5.5):
            po = p_powyzej(linia, pr["kartki"])
            t += [(f"Kartki powyżej {linia}", po, None, ("kartki", ">", linia)),
                  (f"Kartki poniżej {linia}", 1 - po, None, ("kartki", "<", linia))]
    if pr.get("rozne"):
        for linia in (7.5, 8.5, 9.5, 10.5, 11.5):
            po = p_powyzej(linia, pr["rozne"])
            t += [(f"Rożne powyżej {linia}", po, None, ("rozne", ">", linia)),
                  (f"Rożne poniżej {linia}", 1 - po, None, ("rozne", "<", linia))]
    if pr.get("faule"):
        for linia in (19.5, 21.5, 23.5, 25.5, 27.5):
            po = p_powyzej(linia, pr["faule"])
            t += [(f"Faule powyżej {linia}", po, None, ("faule", ">", linia)),
                  (f"Faule poniżej {linia}", 1 - po, None, ("faule", "<", linia))]
    if pr.get("celne_h") is not None:
        lc = pr["celne_h"] + pr["celne_a"]
        for linia in (6.5, 7.5, 8.5, 9.5, 10.5):
            po = p_powyzej(linia, lc)
            t += [(f"Strzały celne powyżej {linia}", po, None, ("celne", ">", linia)),
                  (f"Strzały celne poniżej {linia}", 1 - po, None, ("celne", "<", linia))]
    # statystyki pojedynczej drużyny
    for strona, kto in (("H", "Gospodarz"), ("A", "Gość")):
        lam = lh if strona == "H" else la
        for linia in (0.5, 1.5, 2.5):
            po = p_powyzej(linia, lam)
            t += [(f"{kto}: gole powyżej {linia}", po, None, ("dr", "gole", ">", linia, strona)),
                  (f"{kto}: gole poniżej {linia}", 1 - po, None, ("dr", "gole", "<", linia, strona))]
        rz = pr.get("rozne_h" if strona == "H" else "rozne_a")
        if rz:
            for linia in (2.5, 3.5, 4.5, 5.5, 6.5):
                po = p_powyzej(linia, rz)
                t += [(f"{kto}: rożne powyżej {linia}", po, None, ("dr", "rozne", ">", linia, strona)),
                      (f"{kto}: rożne poniżej {linia}", 1 - po, None, ("dr", "rozne", "<", linia, strona))]
        for co, nazwa_co, linie in (("strzaly", "strzały", (7.5, 9.5, 11.5, 13.5, 15.5)),
                                    ("celne", "strzały celne", (1.5, 2.5, 3.5, 4.5, 5.5, 6.5))):
            lam_s = pr.get(f"{co}_h" if strona == "H" else f"{co}_a")
            if lam_s:
                for linia in linie:
                    po = p_powyzej(linia, lam_s)
                    t += [(f"{kto}: {nazwa_co} powyżej {linia}", po, None, ("dr", co, ">", linia, strona)),
                          (f"{kto}: {nazwa_co} poniżej {linia}", 1 - po, None, ("dr", co, "<", linia, strona))]
        fl = pr.get("faule_h" if strona == "H" else "faule_a")
        if fl:
            for linia in (8.5, 9.5, 10.5, 11.5, 12.5, 13.5):
                po = p_powyzej(linia, fl)
                t += [(f"{kto}: faule powyżej {linia}", po, None, ("dr", "faule", ">", linia, strona)),
                      (f"{kto}: faule poniżej {linia}", 1 - po, None, ("dr", "faule", "<", linia, strona))]
        kt = pr.get("kartki_h" if strona == "H" else "kartki_a")
        if kt:
            for linia in (0.5, 1.5, 2.5, 3.5):
                po = p_powyzej(linia, kt)
                t += [(f"{kto}: kartki powyżej {linia}", po, None, ("dr", "kartki", ">", linia, strona)),
                      (f"{kto}: kartki poniżej {linia}", 1 - po, None, ("dr", "kartki", "<", linia, strona))]
    wyniki = sorted(((macierz[i][j], f"{i}:{j}") for i in range(6) for j in range(6)), reverse=True)[:3]
    return t, wyniki


# ---------- skuteczność typu w historii ----------
def wartosc(w, co):
    return wart_mecz(w, co)


def trafia(w, druzyna, spec, odwroc=False):
    """Czy typ 'wszedłby' w meczu w? Wynik 1X2 z perspektywy 'druzyna'."""
    gh, ga = num(w, "FTHG"), num(w, "FTAG")
    if gh is None or ga is None:
        return None
    if spec[0] == "res":
        moje, ich = (gh, ga) if w["HomeTeam"].strip() == druzyna else (ga, gh)
        r = "W" if moje > ich else "D" if moje == ich else "L"
        cel = spec[1]
        if odwroc:  # forma gościa: "1" = gość przegrywa
            cel = cel.translate(str.maketrans("WL", "LW"))
        return r in cel
    if spec[0] == "btts":
        return (gh > 0 and ga > 0) == spec[1]
    if spec[0] == "dr":
        _, co, op, linia, strona = spec
        wlasne = (strona == "H") != odwroc        # statystyka tej drużyny czy jej rywala
        jest_gosp = w["HomeTeam"].strip() == druzyna
        bierz_gosp = jest_gosp == wlasne
        v = wart_strona(w, co, bierz_gosp)
        if v is None:
            return None
        return v > linia if op == ">" else v < linia
    v = wartosc(w, spec[0])
    if v is None:
        return None
    return v > spec[2] if spec[1] == ">" else v < spec[2]


def skutecznosc(mecze, druzyna, spec, odwroc=False):
    wyn = [trafia(w, druzyna, spec, odwroc) for w in mecze]
    wyn = [x for x in wyn if x is not None]
    return (sum(wyn), len(wyn)) if wyn else (0, 0)


def wiersz_lab(w, druz):
    """Jeden mecz do „Sprawdź własną linię”: [data, rywal, u siebie, gole swoje/rywala, rożne, kartki, strzały, celne]."""
    gosp = w["HomeTeam"].strip() == druz
    rywal = (w["AwayTeam"] if gosp else w["HomeTeam"]).strip()
    r = [data_meczu(w).strftime("%d.%m.%y"), rywal, 1 if gosp else 0]
    for co in ("gole", "rozne", "kartki", "strzaly", "celne", "faule"):
        for strona in (gosp, not gosp):
            v = wart_strona(w, co, strona)
            r.append(None if v is None else int(v))
    return r


def ostatnie_mecze(liga, druzyna, n):
    if liga is None:
        return []
    m = [w for w in liga.wszystkie if druzyna in (w["HomeTeam"].strip(), w["AwayTeam"].strip())]
    m.sort(key=data_meczu, reverse=True)
    return m[:n]


def rynek_kat(spec):
    co = spec[1] if spec[0] == "dr" else spec[0]
    return {"res": "wynik", "btts": "bramki", "gole": "bramki", "rozne": "rozne", "kartki": "kartki",
            "strzaly": "strzaly", "celne": "strzaly", "faule": "faule"}.get(co, "inne")


_PMF = {}


def _pmf(lam):
    k = round(lam, 2)
    if k not in _PMF:
        _PMF[k] = [pois(i, k) for i in range(11)]
    return _PMF[k]


def lambdy_rynku(kursy):
    """Gole oczekiwane, które najlepiej pasują do kursów bukmacherów (1X2 + gole 2.5, bez marży)."""
    if not all(k in kursy for k in "HDA"):
        return None
    inv = [1 / kursy[k][0] for k in "HDA"]
    cel = [x / sum(inv) for x in inv]
    cel_o = None
    if ">2.5" in kursy and "<2.5" in kursy:
        o, u = 1 / kursy[">2.5"][0], 1 / kursy["<2.5"][0]
        cel_o = o / (o + u)

    def blad(lh, la):
        ph, pa = _pmf(lh), _pmf(la)
        cum, c = [], 0.0
        for x in pa:
            c += x
            cum.append(c)
        p1 = sum(ph[i] * cum[i - 1] for i in range(1, 11))
        px = sum(ph[i] * pa[i] for i in range(11))
        e = (p1 - cel[0]) ** 2 + (px - cel[1]) ** 2 + (1 - p1 - px - cel[2]) ** 2
        if cel_o is not None:
            t = lh + la
            e += (1 - math.exp(-t) * (1 + t + t * t / 2) - cel_o) ** 2
        return e
    best = min(((blad(x / 10, y / 10), x / 10, y / 10) for x in range(2, 39) for y in range(2, 39)))
    _, bx, by = best
    best = min(((blad(bx + i / 50, by + j / 50), bx + i / 50, by + j / 50)
                for i in range(-5, 6) for j in range(-5, 6) if bx + i / 50 > 0.05 and by + j / 50 > 0.05))
    return best[1], best[2]


def mieszaj_z_rynkiem(pr, kursy):
    """Łączy gole oczekiwane modelu z tymi, które wynikają z kursów (rynek wie o składach/kontuzjach)."""
    w = MODEL["waga_modelu"]
    if w >= 1 or not kursy:
        return
    m = lambdy_rynku(kursy)
    if not m:
        return
    pr["lam_model"] = (pr["lam_h"], pr["lam_a"])
    pr["lam_h"] = w * pr["lam_h"] + (1 - w) * m[0]
    pr["lam_a"] = w * pr["lam_a"] + (1 - w) * m[1]


NAUKA = {}   # rynek -> punkty poprawki z PRAWDZIWYCH rozliczeń (uczone raz w tygodniu)


def _interp(pkt, p):
    if p <= pkt[0][0]:
        return min(0.99, max(0.01, p + (pkt[0][1] - pkt[0][0])))
    if p >= pkt[-1][0]:
        return min(0.99, max(0.01, p + (pkt[-1][1] - pkt[-1][0])))
    for (x1, y1), (x2, y2) in zip(pkt, pkt[1:]):
        if x1 <= p <= x2:
            return min(0.99, max(0.01, y1 + (y2 - y1) * (p - x1) / ((x2 - x1) or 1)))
    return p


def naucz(p, rk):
    """Poprawka z nauki tygodniowej (jak naprawdę wchodziły typy z tego rynku)."""
    pkt = NAUKA.get(rk)
    return _interp(pkt, p) if pkt else p


def ucz_sie(cache, historia, dni=7, min_typow=150):
    """Raz w tygodniu: porównuje obiecane procenty z tym, co weszło, i uczy poprawkę dla każdego rynku.
    Zabezpieczenia: duża próba, wygładzanie, max 10 pkt proc. poprawki i 5 pkt zmiany na tydzień,
    a poprawka wchodzi tylko wtedy, gdy poprawia wynik na najnowszych typach, których nie widziała."""
    st = cache.get("nauka2|stan") or {"data": None, "krzywe": {}, "dziennik": []}
    dzis = date.today()
    if st.get("data") and (dzis - date.fromisoformat(st["data"])).days < dni:
        NAUKA.update({k: [tuple(x) for x in v] for k, v in st.get("krzywe", {}).items()})
        cache.set("nauka2|stan", st)                      # odświeżamy datę, żeby sprzątanie jej nie usunęło
        return st
    stare = {k: [tuple(x) for x in v] for k, v in st.get("krzywe", {}).items()}
    grupy = {}
    for e in historia.values():
        if "wynik" not in e:
            continue
        for t in e.get("typy", []):
            p0 = t.get("p0", t.get("p"))
            if t.get("traf") is None or t.get("zwrot") or not p0 or not t.get("rk"):
                continue
            klucz = "zaw: " + t["typ"].rsplit(": ", 1)[-1] if t["rk"] == "zaw" else t["rk"]
            grupy.setdefault(klucz, []).append((start_meczu(e) or datetime.min, float(p0), 1 if t["traf"] else 0))

    def krzywa(dane, stara, zaw=False):
        # typy na zawodników są wybierane spośród setek serii, więc zawyżają dużo mocniej - większe widełki
        lacznie, tydzien = (0.35, 0.20) if zaw else (0.10, 0.05)
        pkt = []
        for od in range(30, 100, 10):
            b = [(p, t) for _, p, t in dane if od / 100 <= p < (od + 10) / 100]
            if len(b) < 25:
                continue
            sr_ = sum(p for p, _ in b) / len(b)
            fakt = sum(t for _, t in b) / len(b)
            y = (fakt * len(b) + sr_ * 80) / (len(b) + 80)             # wygładzenie
            y = min(sr_ + lacznie, max(sr_ - lacznie, y))                       # max 10 pkt poprawki
            poprz = _interp(stara, sr_) if stara else sr_
            y = min(poprz + tydzien, max(poprz - tydzien, y))                   # max 5 pkt zmiany na tydzień
            pkt.append((round(sr_, 4), round(y, 4)))
        return pkt if len(pkt) >= 2 else None

    brier = lambda dane, f: sum((f(p) - t) ** 2 for _, p, t in dane) / len(dane)
    nowe, zmiany = {}, []
    for rk, xs in sorted(grupy.items()):
        if len(xs) < (100 if rk.startswith("zaw") else min_typow):
            continue
        xs.sort()
        ciecie = int(len(xs) * 0.7)
        trening, test = xs[:ciecie], xs[ciecie:]
        czy_zaw = rk.startswith("zaw")
        k_tr = krzywa(trening, stare.get(rk), czy_zaw)
        obiec = sum(p for _, p, _ in xs) / len(xs) * 100
        weszlo = sum(t for _, _, t in xs) / len(xs) * 100
        b0 = brier(test, lambda p: p)
        b1 = brier(test, lambda p: _interp(k_tr, p)) if k_tr else b0
        if k_tr and b1 < b0 - 0.0003:
            k = krzywa(xs, stare.get(rk), czy_zaw)
            if k:
                nowe[rk] = k
                przes = sum(_interp(k, p) - p for _, p, _ in xs) / len(xs) * 100
                zmiany.append({"rk": rk, "n": len(xs), "obiec": round(obiec, 1), "weszlo": round(weszlo, 1),
                               "przes": round(przes, 1), "decyzja": "poprawka"})
                continue
        zmiany.append({"rk": rk, "n": len(xs), "obiec": round(obiec, 1), "weszlo": round(weszlo, 1),
                       "przes": 0, "decyzja": "bez zmian"})
    for rk, xs in grupy.items():
        if len(xs) < (100 if rk.startswith("zaw") else min_typow):
            zmiany.append({"rk": rk, "n": len(xs), "decyzja": "za mało typów"})
    st = {"data": dzis.isoformat(), "krzywe": nowe,
          "dziennik": ([{"data": dzis.strftime("%d.%m.%Y"), "zmiany": zmiany}] + st.get("dziennik", []))[:12]}
    cache.set("nauka2|stan", st)
    NAUKA.clear()
    NAUKA.update({k: [tuple(x) for x in v] for k, v in nowe.items()})
    print(f"  Nauka tygodniowa: poprawka dla {len(nowe)} rynków "
          f"({', '.join(f'{z['rk']} {z['przes']:+.1f} pkt' for z in zmiany if z['decyzja'] == 'poprawka') or 'brak'})")
    return st


def kalibruj(p, rk):
    """Poprawia prawdopodobieństwo według tego, jak takie typy wchodziły w backteście."""
    if not MODEL["kalibracja"]:
        return p
    pkt = KALIBRACJA.get(rk) or KALIBRACJA.get("wszystkie")
    if not pkt:
        return p
    if p <= pkt[0][0]:
        return min(0.99, max(0.01, p + (pkt[0][1] - pkt[0][0])))
    if p >= pkt[-1][0]:
        return min(0.99, max(0.01, p + (pkt[-1][1] - pkt[-1][0])))
    for (x1, y1), (x2, y2) in zip(pkt, pkt[1:]):
        if x1 <= p <= x2:
            return min(0.99, max(0.01, y1 + (y2 - y1) * (p - x1) / ((x2 - x1) or 1)))
    return p


def licz_kalibracje(pary):
    """pary: (kategoria, prognoza, wszedł). Zwraca słownik punktów kalibracji (wygładzonych)."""
    wynik = {}
    for kat in {k for k, _, _ in pary} | {"wszystkie"}:
        xs = [(p, t) for k, p, t in pary if kat == "wszystkie" or k == kat]
        if len(xs) < 60:
            continue
        pkt = []
        for od in range(0, 100, 10):
            b = [(p, t) for p, t in xs if od / 100 <= p < (od + 10) / 100]
            if len(b) < 15:
                continue
            sr = sum(p for p, _ in b) / len(b)
            fakt = sum(t for _, t in b) / len(b)
            pkt.append((sr, (fakt * len(b) + sr * 30) / (len(b) + 30)))   # wygładzenie małych próbek
        if len(pkt) >= 2:
            wynik[kat] = pkt
    return wynik


def kursy_z_terminarza(w):
    """Średnie kursy rynku z pliku fixtures (jeśli są)."""
    def k(*klucze):
        for kl in klucze:
            v = num(w, kl)
            if v:
                return v
        return None
    return {"H": k("AvgH", "B365H", "AvgCH", "PSH"), "D": k("AvgD", "B365D", "AvgCD", "PSD"),
            "A": k("AvgA", "B365A", "AvgCA", "PSA"),
            ">2.5": k("Avg>2.5", "B365>2.5"), "<2.5": k("Avg<2.5", "B365<2.5")}


# ---------- pamięć podręczna (oszczędza limity API) ----------
class Cache:
    def __init__(self, sciezka):
        import json
        import os
        self.sciezka, self.d = sciezka, {}
        if sciezka and os.path.exists(sciezka):
            try:
                with open(sciezka, encoding="utf-8") as f:
                    self.d = json.load(f)
            except Exception:
                self.d = {}

    def get(self, klucz, ttl_h=None):
        import time
        w = self.d.get(klucz)
        if not w:
            return None
        if ttl_h is not None and time.time() - w["t"] > ttl_h * 3600:
            return None
        return w["v"]

    def set(self, klucz, v):
        import time
        self.d[klucz] = {"t": time.time(), "v": v}

    def zapisz(self):
        import json
        import time
        if not self.sciezka:
            return
        stare = time.time() - 40 * 86400          # sprzątanie po 40 dniach
        self.d = {k: v for k, v in self.d.items() if v["t"] > stare}
        with open(self.sciezka, "w", encoding="utf-8") as f:
            json.dump(self.d, f)


def pobierz_json(url, naglowki=None):
    import json
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(naglowki or {})})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode()), r.headers


# ---------- kursy bukmacherów: The Odds API ----------
ODDS_KLUCZE = {
    "E0": "soccer_epl", "E1": "soccer_efl_champ", "SP1": "soccer_spain_la_liga",
    "I1": "soccer_italy_serie_a", "D1": "soccer_germany_bundesliga", "F1": "soccer_france_ligue_one",
    "N1": "soccer_netherlands_eredivisie", "P1": "soccer_portugal_primeira_liga",
    "B1": "soccer_belgium_first_div", "T1": "soccer_turkey_super_league", "SC0": "soccer_spl",
    "G1": "soccer_greece_super_league", "ARG": "soccer_argentina_primera_division",
    "BRA": "soccer_brazil_campeonato", "POL": "soccer_poland_ekstraklasa", "LM": "soccer_uefa_champs_league",
    "LE": "soccer_uefa_europa_league", "LK": "soccer_uefa_europa_conference_league",
    "FAC": "soccer_fa_cup", "EFL": "soccer_england_efl_cup", "CIT": "soccer_italy_coppa_italia",
    "DFB": "soccer_germany_dfb_pokal", "CDR": "soccer_spain_copa_del_rey", "CDF": "soccer_france_coupe_de_france",
}


def kursy_odds_api(klucz, kody, cache, ttl_h, regiony="eu"):
    """Zwraca {kod_ligi: [ {h, g, data, rynki:{'H':(kurs,buk),...}} ]}. Najlepszy kurs z wielu bukmacherów."""
    wynik = {}
    for kod in kody:
        sk = ODDS_KLUCZE.get(kod)
        if not sk:
            continue
        ck = f"odds|{sk}|{regiony}"
        dane = cache.get(ck, ttl_h)
        if dane is None:
            try:
                url = (f"https://api.the-odds-api.com/v4/sports/{sk}/odds?apiKey={klucz}"
                       f"&regions={regiony}&markets=h2h,totals&oddsFormat=decimal")
                dane, nag = pobierz_json(url)
                cache.set(ck, dane)
                print(f"  Kursy {NAZWY.get(kod, kod)}: {len(dane)} meczów (zostało zapytań: {nag.get('x-requests-remaining')})")
            except Exception as e:
                dane = cache.get(ck)              # limit wyczerpany / błąd -> ostatnie zapamiętane kursy
                print(f"  Kursy {NAZWY.get(kod, kod)}: nie pobrano ({e})"
                      + (" - używam ostatnich zapamiętanych" if dane else ""))
                if not dane:
                    continue
        lista = []
        for ev in dane:
            rynki = {}
            for bm in ev.get("bookmakers", []):
                for m in bm.get("markets", []):
                    for o in m.get("outcomes", []):
                        if m["key"] == "h2h":
                            k = "H" if o["name"] == ev["home_team"] else "A" if o["name"] == ev["away_team"] else "D"
                        elif m["key"] == "totals" and o.get("point") is not None:
                            k = (">" if o["name"] == "Over" else "<") + f'{float(o["point"]):g}'
                        else:
                            continue
                        if k not in rynki or o["price"] > rynki[k][0]:
                            rynki[k] = (o["price"], bm["title"])
            try:
                d = datetime.strptime(ev["commence_time"][:16], "%Y-%m-%dT%H:%M")
                d = d.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
            except Exception:
                d = None
            lista.append({"h": ev["home_team"], "g": ev["away_team"], "data": d, "rynki": rynki})
        wynik[kod] = lista
    return wynik


def dopasuj_kursy(kursy_api, kod, h, g, dzien):
    lista = kursy_api.get(kod) or []
    if not lista:
        return {}
    idx = {}
    for i, e in enumerate(lista):
        idx.setdefault(normalizuj(e["h"]), []).append(i)
    k = znajdz(h, idx)
    for i in idx.get(k, []):
        e = lista[i]
        if znajdz(g, {normalizuj(e["g"]): 1}) and (not e["data"] or not dzien or abs((e["data"].date() - dzien).days) <= 1):
            return e["rynki"]
    return {}


# ---------- zawodnicy: API-Football ----------
AF = "https://v3.football.api-sports.io"


class ApiFootball:
    def __init__(self, klucz, cache):
        self.klucz, self.cache, self.uzyte = klucz, cache, 0
        self.wyczerpane = False
        d = datetime.now().date()
        # darmowy plan: tylko wczoraj / dziś / jutro (zapamiętujemy przesunięcia względem dziś, nie daty)
        przes = cache.get("af|okno_dni") or [-1, 1]
        self.okno = [str(d + timedelta(days=przes[0])), str(d + timedelta(days=przes[1]))]

    def get(self, sciezka, ttl_h=None, zapisz=True):
        dane = self.cache.get("af|" + sciezka, ttl_h) if zapisz else None   # zapisz=False: zawsze świeże dane
        if dane is not None:
            return dane
        if self.wyczerpane:
            return self.cache.get("af|" + sciezka)   # stare dane lepsze niż żadne
        import time
        try:
            j, nag = pobierz_json(AF + sciezka, {"x-apisports-key": self.klucz})
            self.uzyte += 1
            self.pozostalo = nag.get("x-ratelimit-requests-remaining", getattr(self, "pozostalo", None))
            time.sleep(6.5)                       # darmowy plan: max 10 zapytań na minutę
            if j.get("errors"):
                import re
                m = re.search(r"from (\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})", str(j["errors"]))
                if m:
                    self.okno = [m.group(1), m.group(2)]
                    d0 = datetime.now().date()
                    self.cache.set("af|okno_dni", [(date.fromisoformat(m.group(1)) - d0).days,
                                                   (date.fromisoformat(m.group(2)) - d0).days])
                print(f"  API-Football: {j['errors']}")
                if "requests" in str(j["errors"]).lower() or "limit" in str(j["errors"]).lower():
                    self.wyczerpane = True
                    print("  API-Football: dzienny limit wyczerpany - dalej używam zapamiętanych danych")
                return self.cache.get("af|" + sciezka)
            if nag.get("x-ratelimit-requests-remaining") == "0":
                self.wyczerpane = True
            if zapisz:
                self.cache.set("af|" + sciezka, j["response"])
            return j["response"]
        except Exception as e:
            print(f"  API-Football: błąd {e}")
            return self.cache.get("af|" + sciezka)


def w_oknie(af, dzien):
    return af.okno[0] <= dzien <= af.okno[1]


def lista_dnia(af, dzien, ttl_h):
    """Mecze z danego dnia (YYYY-MM-DD) w skróconej postaci - zapamiętywane, żeby nie zużywać limitu.
    Uczy się też nazw drużyn -> identyfikatorów API-Football."""
    k = f"afd|{dzien}"
    dane = af.cache.get(k, ttl_h)
    if dane is not None:
        return dane
    if not w_oknie(af, dzien):          # poza oknem darmowego planu - nie pytamy (każde pytanie zużywa limit)
        return af.cache.get(k) or []
    pelne = af.get(f"/fixtures?date={dzien}&timezone=Europe/Warsaw", zapisz=False)
    if pelne is None:
        return af.cache.get(k) or []
    dane = [{"fixture": {"id": f["fixture"]["id"], "status": {"short": (f["fixture"].get("status") or {}).get("short")}},
             "teams": {"home": {"id": f["teams"]["home"]["id"], "name": f["teams"]["home"]["name"]},
                       "away": {"id": f["teams"]["away"]["id"], "name": f["teams"]["away"]["name"]}},
             "goals": f.get("goals")} for f in pelne]
    af.cache.set(k, dane)
    nazwy = af.cache.get("af|nazwy") or {}
    import re as _re
    mlodziez = _re.compile(r"\b(u1[5-9]|u2[0-3]|ii|b|w|women|reserves?|youth)\b", _re.I)
    for f in dane:
        for s in ("home", "away"):
            nz = f["teams"][s]["name"]
            if mlodziez.search(nz):          # juniorzy, rezerwy, kobiety - pomijamy
                continue
            nazwy[normalizuj(nz)] = [f["teams"][s]["id"], nz]
    af.cache.set("af|nazwy", nazwy)
    return dane


def _zapisz_fx(af, fid, info, gracze_bloki):
    af.cache.set(f"af|fx|{fid}", {
        "gole": info.get("gole"), "teams": info.get("teams"),
        "players": [{"team": p["team"]["id"], "players": [
            {"name": x["player"]["name"], "s": x["statistics"][0] if x.get("statistics") else {}}
            for x in p.get("players", [])]} for p in gracze_bloki]})


def _ma_dane(af, fid):
    c = af.cache.get(f"af|fx|{fid}")
    return bool(c and c.get("players"))


def id_druzyny(af, nazwa):
    import re as _re
    nazwy = {k: v for k, v in (af.cache.get("af|nazwy") or {}).items()
             if not _re.search(r"\b(u1[5-9]|u2[0-3]|ii|b|w|women|reserves?|youth)\b", v[1], _re.I)}
    k = znajdz(nazwa, nazwy)
    return tuple(nazwy[k]) if k else None


def zbieraj_zawodnikow(af, terminarz, wszystkie_druzyny=(), limit=60):
    """Codziennie dopisuje statystyki zawodników z meczów z wczoraj/dziś drużyn, które niedługo grają.
    Darmowy plan widzi tylko wczoraj-jutro, więc baza rośnie z dnia na dzień."""
    dzis = datetime.now().date()
    for n in (1, 0, -1):                                  # wczoraj, dziś, jutro (nazwy drużyn + wyniki)
        lista_dnia(af, str(dzis - timedelta(days=n)), 2 if n >= 0 else 6)
    interes, pilne = set(), set()        # pilne = grają w najbliższych dniach (pobierane najpierw)
    for w in terminarz:
        for nazwa in (w.get("HomeTeam", ""), w.get("AwayTeam", "")):
            t = id_druzyny(af, nazwa)
            if t:
                pilne.add(t[0])
    for nazwa in wszystkie_druzyny:
        t = id_druzyny(af, nazwa)
        if t:
            interes.add(t[0])
    interes |= pilne
    pobrane = 0
    kolejka = []
    for n in (1, 0):
        dzien = str(dzis - timedelta(days=n))
        for f in lista_dnia(af, dzien, 2):
            ids = (f["teams"]["home"]["id"], f["teams"]["away"]["id"])
            if ids[0] in interes or ids[1] in interes:
                kolejka.append((0 if (ids[0] in pilne or ids[1] in pilne) else 1, dzien, f))
    kolejka.sort(key=lambda x: x[0])
    for _, dzien, f in kolejka:
        if True:
            if (f["fixture"]["status"] or {}).get("short") not in ("FT", "AET", "PEN"):
                continue
            fid = f["fixture"]["id"]
            for s in ("home", "away"):
                tid = f["teams"][s]["id"]
                if tid not in interes:
                    continue
                idx = af.cache.get(f"aft|{tid}") or []
                if fid not in [x[1] for x in idx]:
                    idx.append([dzien, fid])
                    af.cache.set(f"aft|{tid}", sorted(idx, reverse=True)[:12])
                if not _ma_dane(af, fid) and pobrane < limit and not af.wyczerpane:
                    r = af.get(f"/fixtures/players?fixture={fid}", zapisz=False)
                    pobrane += 1
                    if r:
                        _zapisz_fx(af, fid, {"gole": f.get("goals"), "teams": f.get("teams")}, r)
    ile = sum(1 for t in pilne if len([1 for _, i in (af.cache.get(f"aft|{t}") or []) if _ma_dane(af, i)]) >= 3)
    print(f"  [zawodnicy] zbieranie: pobrano statystyki {pobrane} meczów; drużyn grających wkrótce z min. 3 meczami "
          f"w bazie: {ile}/{len(pilne)} (baza rośnie codziennie)")


def zawodnicy_meczu(af, data, h, g, lam_h, lam_a, ile=6):
    """Typy na zawodników z serią albo dużą szansą. Zwraca listę typów (jak dla meczu)."""
    import math
    th, tg = id_druzyny(af, h), id_druzyny(af, g)
    if not th or not tg:
        return []
    druzyny = [({"id": th[0], "name": th[1]}, lam_h, "H"), ({"id": tg[0], "name": tg[1]}, lam_a, "A")]
    ostatnie, info = {}, {}
    for t, _, _ in druzyny:
        ostatnie[t["id"]] = [i for _, i in (af.cache.get(f"aft|{t['id']}") or [])][:ile]
    ma_dane = lambda fid: _ma_dane(af, fid)
    for t, _, _ in druzyny:
        n_ok = sum(1 for i in ostatnie.get(t["id"], []) if ma_dane(i))
        if n_ok < 3:
            print(f"   [zawodnicy] {t['name']}: w bazie {n_ok} mecz(e) ze statystykami - potrzeba 3 (zbieram codziennie)")
    dane = []
    for t, lam, strona in druzyny:
        mecze = [af.cache.get(f"af|fx|{i}") for i in ostatnie.get(t["id"], [])]
        mecze = [m for m in mecze if m and m.get("players")]       # od najnowszego
        if len(mecze) < 3:
            continue
        gole_druz = []
        for m in mecze:
            if not m.get("teams") or not m.get("gole"):
                continue
            dom = m["teams"]["home"]["id"] == t["id"]
            gole_druz.append(m["gole"].get("home" if dom else "away") or 0)
        gracze = {}
        for m in mecze:
            for blok in m["players"]:
                if blok["team"] != t["id"]:
                    continue
                for x in blok["players"]:
                    s = x["s"] or {}
                    mins = (s.get("games") or {}).get("minutes") or 0
                    if not mins:
                        continue
                    g_ = (s.get("goals") or {})
                    sh = (s.get("shots") or {})
                    c = (s.get("cards") or {})
                    gracze.setdefault(x["name"], []).append({
                        "min": mins, "gol": g_.get("total") or 0, "as": g_.get("assists") or 0,
                        "sot": sh.get("on") or 0, "sh": sh.get("total") or 0,
                        "kar": (c.get("yellow") or 0) + (c.get("red") or 0),
                        "fc": (s.get("fouls") or {}).get("committed") or 0,
                        "fs": (s.get("fouls") or {}).get("drawn") or 0,
                        "tk": (s.get("tackles") or {}).get("total") or 0})
        dane.append((t["name"], lam, strona, gole_druz, gracze))
    return typy_z_wystepow(h, g, dane)


def typy_z_wystepow(h, g, dane):
    """dane: [(nazwa drużyny, oczekiwane gole, 'H'/'A', gole drużyny w ost. meczach, {zawodnik: [występy od najnowszego]})]"""
    import math
    typy_zaw = []
    for nazwa_druz, lam, strona, gole_druz, gracze in dane:
        t = {"name": nazwa_druz}
        sr_gole = max(0.5, sum(gole_druz) / len(gole_druz)) if gole_druz else max(0.5, lam)
        f_atak = min(1.6, max(0.6, lam / sr_gole))
        for imie, wyst in gracze.items():
            if len(wyst) < 3 or sum(1 for w in wyst[:5] if w["min"] >= 45) < 3:
                continue                       # tylko regularnie grający
            mins = sum(w["min"] for w in wyst)
            oczek_min = min(90, sum(w["min"] for w in wyst[:5]) / len(wyst[:5]))
            rynki = [
                ("strzeli gola", "gol", 1, f_atak, 0.45, 3),
                ("asysta", "as", 1, f_atak, 0.35, 3),
                ("celny strzał 1+", "sot", 1, f_atak ** 0.5, 0.75, 5),
                ("strzały 2+", "sh", 2, f_atak ** 0.5, 0.70, 5),
                ("kartka", "kar", 1, 1.0, 0.40, 3),
                ("faule 1+", "fc", 1, 1.0, 0.80, 5),
                ("faule 2+", "fc", 2, 1.0, 0.60, 4),
                ("faulowany 1+", "fs", 1, 1.0, 0.80, 5),
                ("faulowany 2+", "fs", 2, 1.0, 0.60, 4),
                ("odbiory 1+", "tk", 1, 1.0, 0.80, 5),
                ("odbiory 2+", "tk", 2, 1.0, 0.62, 4),
            ]
            wszystkie = wyst
            for nazwa, pole, prog, f_adj, p_min, seria_min in rynki:
                wyst = [w for w in wszystkie if w.get(pole) is not None]
                if len(wyst) < 4 and len(wyst) < len(wszystkie):
                    continue                   # za mało meczów z tą statystyką (np. odbiory jeszcze się dociągają)
                if len(wyst) < 3:
                    continue
                mins = sum(w["min"] for w in wyst)
                suma = sum(w[pole] for w in wyst)
                if pole == "kar":
                    suma, mins_ = suma + 0.18, mins + 90  # wygładzenie małej próbki
                else:
                    mins_ = mins
                lam_g = suma / mins_ * oczek_min * f_adj
                p = 1 - sum(math.exp(-lam_g) * lam_g ** k / math.factorial(k) for k in range(prog))
                traf = [w[pole] >= prog for w in wyst]
                emp = sum(traf) / len(traf)
                p = 0.6 * p + 0.4 * emp
                seria = 0
                for x in traf:
                    if not x:
                        break
                    seria += 1
                if p >= p_min or seria >= seria_min:
                    p0 = min(p, 0.97)
                    p = min(naucz(p0, "zaw: " + nazwa), 0.97)
                    typy_zaw.append({
                        "kat": "zaw", "rk": "zaw", "typ": f"{imie} ({t['name']}): {nazwa}", "p": round(p * 100, 1), "p0": round(p0, 4),
                        "kurs": round(1 / p, 2), "rynek": None, "value": False,
                        "fh": [sum(traf), len(traf)] if strona == "H" else [0, 0],
                        "fg": [sum(traf), len(traf)] if strona == "A" else [0, 0],
                        "h2h": [0, 0], "seria": seria, "spec": ["zaw", imie, pole, prog, strona], "uw": wyst[0].get("_uw"),
                        "ost": "".join("✓" if x else "✗" for x in traf[:5])})
    typy_zaw.sort(key=lambda x: (-x["seria"], -x["p"]))
    ile_r, wybrane = {}, []
    for x in typy_zaw:                         # max 4 na rynek, żeby np. faule nie zasłoniły strzałów i goli
        r = x["typ"].rsplit(": ", 1)[-1]
        if ile_r.get(r, 0) < 4:
            ile_r[r] = ile_r.get(r, 0) + 1
            wybrane.append(x)
    print(f"   [zawodnicy] {h} - {g}: typów na zawodników {len(wybrane)}")
    return wybrane[:16]


# ---------- BACKTEST ----------
def backtest(a, surowe, sciezka_html):
    """Prognozy dla N ostatnich rozegranych meczów, liczone tylko z danych sprzed meczu.
    Porównuje stary model (bez ulepszeń) z nowym."""
    stawka, podatek = 100.0, 0.88
    kandydaci = []
    for kod, mecze in surowe.items():
        if kod in PUCHARY:
            continue
        for w, waga in mecze:
            if waga >= 1.0 and num(w, "FTHG") is not None and num(w, "FTAG") is not None:
                kandydaci.append((data_meczu(w), kod, w))
    kandydaci.sort(key=lambda x: x[0], reverse=True)

    def symuluj(cfg, limit, tylko=None):
        zapas = dict(MODEL)
        MODEL.update(cfg)
        MODEL["kalibracja"] = False            # w backteście nigdy nie podglądamy przyszłości
        wyniki, cache_lig = [], {}
        try:
            for d, kod, w in kandydaci:
                if len(wyniki) >= limit:
                    break
                if tylko is not None and (kod, d, w["HomeTeam"].strip()) not in tylko:
                    continue
                klucz = (kod, d.date())
                if klucz not in cache_lig:
                    cache_lig[klucz] = Liga([(x, wg) for x, wg in surowe[kod] if data_meczu(x) < d],
                                            d, MODEL["polowa"])
                h, g = w["HomeTeam"].strip(), w["AwayTeam"].strip()
                pr = cache_lig[klucz].prognoza(h, g, sedzia=(w.get("Referee") or "").strip() or None)
                if not pr:
                    continue
                kursy = {k: (v, "") for k, v in kursy_z_terminarza(w).items() if v}
                mieszaj_z_rynkiem(pr, kursy)
                t, _ = typy(pr)
                typy_m = []
                for nazwa, p, kl, spec in t:
                    traf = trafia(w, h, spec)
                    if traf is None:
                        continue
                    nazwa = nazwa.replace("Gospodarz:", f"{h}:", 1).replace("Gość:", f"{g}:", 1)
                    typy_m.append({"typ": nazwa, "p": p, "rk": rynek_kat(spec),
                                   "kurs": kursy[kl][0] if kl and kl in kursy else None, "traf": traf})
                wyniki.append({"data": d, "kod": kod, "liga": NAZWY.get(kod, kod), "h": h, "g": g,
                               "wynik": f'{int(num(w, "FTHG"))}:{int(num(w, "FTAG"))}', "typy": typy_m})
        finally:
            MODEL.clear()
            MODEL.update(zapas)
        wyniki.sort(key=lambda x: x["data"])
        return wyniki

    mn, mx = a.min_proc / 100, a.max_proc / 100

    def rozlicz(zaklady):
        n = len(zaklady)
        tr = sum(1 for _, ok in zaklady if ok)
        zwrot = sum(stawka * k for k, ok in zaklady if ok)
        zwrot_pod = sum(stawka * podatek * k for k, ok in zaklady if ok)
        bil, krzywa = 0.0, []
        for k, ok in zaklady:
            bil += (stawka * podatek * k if ok else 0) - stawka
            krzywa.append(round(bil, 2))
        return {"n": n, "traf": tr, "proc": tr / n * 100 if n else 0, "postawiono": n * stawka,
                "zwrot": zwrot, "zysk": zwrot - n * stawka, "zysk_pod": zwrot_pod - n * stawka,
                "roi": (zwrot - n * stawka) / (n * stawka) * 100 if n else 0,
                "sr_kurs": sum(k for k, _ in zaklady) / n if n else 0, "krzywa": krzywa}

    def ocen(wyniki):
        pojedyncze, wybrane, value, kupony, ogolem = [], [], [], [], []
        for m in wyniki:
            kand = [x for x in m["typy"] if x["kurs"] and mn <= x["p"] <= mx]
            if kand:
                x = max(kand, key=lambda x: x["p"])
                pojedyncze.append((x["kurs"], x["traf"]))
                wybrane.append((m, x))
            for x in m["typy"]:
                if x["kurs"] and a.value_prog < x["p"] * x["kurs"] <= 1.4:
                    value.append((x["kurs"], x["traf"]))
            kand = [x for x in m["typy"] if mn <= x["p"] <= mx]
            if kand:
                ogolem.append(max(kand, key=lambda x: x["p"]))
        for i in range(0, len(wybrane) - 1, 2):
            (_, x1), (_, x2) = wybrane[i], wybrane[i + 1]
            kupony.append((x1["kurs"] * x2["kurs"], x1["traf"] and x2["traf"]))
        wsz = [x for m in wyniki for x in m["typy"]]
        w12 = [x for x in wsz if x["rk"] == "wynik" and x["typ"][:1] in "1X2" and len(x["typ"].split()[0]) == 1]
        brier = lambda xs: sum((x["p"] - x["traf"]) ** 2 for x in xs) / len(xs) if xs else 0
        return {"strategie": [("Najpewniejszy typ z kursem (1 mecz = 1 kupon)", rozlicz(pojedyncze)),
                              ("Value bety (pojedynczo)", rozlicz(value)),
                              ("Kupony po 2 zdarzenia", rozlicz(kupony))],
                "wybrane": wybrane, "ogolem": ogolem, "brier": brier(wsz), "brier12": brier(w12),
                "pary": [(x["rk"], x["p"], x["traf"]) for x in wsz]}

    nowe = symuluj(MODEL, a.backtest)
    if not nowe:
        print("Backtest: brak meczów do sprawdzenia.")
        return None
    stare = symuluj(MODEL_STARY, a.backtest, {(m["kod"], m["data"], m["h"]) for m in nowe})
    on, os_ = ocen(nowe), ocen(stare)

    # kalibracja: uczymy się na starszej połowie, sprawdzamy na nowszej (uczciwie)
    pol = len(nowe) // 2
    pary_stare = [(x["rk"], x["p"], x["traf"]) for m in nowe[:pol] for x in m["typy"]]
    pary_nowe = [(x["rk"], x["p"], x["traf"]) for m in nowe[pol:] for x in m["typy"]]
    kal_test = licz_kalibracje(pary_stare)
    zapas_k = dict(KALIBRACJA)
    KALIBRACJA.clear()
    KALIBRACJA.update(kal_test)
    zapas_m = MODEL["kalibracja"]
    MODEL["kalibracja"] = True
    b_przed = sum((p - t) ** 2 for _, p, t in pary_nowe) / max(1, len(pary_nowe))
    b_po = sum((kalibruj(p, k) - t) ** 2 for k, p, t in pary_nowe) / max(1, len(pary_nowe)) if kal_test else b_przed
    MODEL["kalibracja"] = zapas_m
    # docelowa kalibracja do dzisiejszych prognoz: ze wszystkich meczów backtestu
    KALIBRACJA.clear()
    kal_wlaczona = bool(kal_test) and b_po < b_przed
    if kal_wlaczona:          # używamy kalibracji tylko, jeśli naprawdę pomaga
        KALIBRACJA.update(licz_kalibracje(on["pary"]))
    try:
        with open(os.path.join(os.path.dirname(sciezka_html) or ".", "kalibracja.json"), "w", encoding="utf-8") as f:
            json.dump(KALIBRACJA, f)
    except Exception:
        pass

    od, do = nowe[0]["data"].strftime("%d.%m.%Y"), nowe[-1]["data"].strftime("%d.%m.%Y")
    print(f"\n===== BACKTEST: {len(nowe)} meczów ({od} - {do}), stawka 100 zł =====")
    print(f"Błąd prognoz (Brier, im mniej tym lepiej): stary {os_['brier']:.4f} -> nowy {on['brier']:.4f}")
    for (nazwa, s), (_, s0) in zip(on["strategie"], os_["strategie"]):
        print(f"{nazwa}: {s['n']} kuponów, wygrane {s['proc']:.1f}%, z podatkiem {s['zysk_pod']:+.0f} zł "
              f"(stary model: {s0['proc']:.1f}%, {s0['zysk_pod']:+.0f} zł)")
    print(f"Kalibracja na nowszej połowie: błąd {b_przed:.4f} -> {b_po:.4f}"
          + (" (włączona)" if b_po < b_przed and kal_test else " (wyłączona - nie pomaga)"))

    # ---- raport HTML ----
    def wykres(kr):
        if len(kr) < 2:
            return ""
        lo, hi = min(kr + [0]), max(kr + [0])
        rng = (hi - lo) or 1
        W, H = 600, 140
        pts = " ".join(f"{i / (len(kr) - 1) * W:.1f},{H - (v - lo) / rng * H:.1f}" for i, v in enumerate(kr))
        y0 = H - (0 - lo) / rng * H
        kol = "#00b050" if kr[-1] >= 0 else "#e0533d"
        return (f'<svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" style="width:100%;height:140px"><line x1="0" x2="{W}" '
                f'y1="{y0:.1f}" y2="{y0:.1f}" stroke="#888" stroke-dasharray="4 4"/><polyline fill="none" stroke="{kol}" '
                f'stroke-width="2" vector-effect="non-scaling-stroke" points="{pts}"/></svg>')

    def lepiej(nowa, stara, mniej_lepiej=False):
        ok = nowa < stara if mniej_lepiej else nowa > stara
        return "#00b050" if ok else "#e0533d" if nowa != stara else "inherit"
    por = f"""<tr><td>Błąd prognoz (Brier) &mdash; wszystkie typy</td><td>{os_['brier']:.4f}</td>
<td style="color:{lepiej(on['brier'], os_['brier'], True)}"><b>{on['brier']:.4f}</b></td></tr>
<tr><td>Błąd prognoz (Brier) &mdash; 1X2</td><td>{os_['brier12']:.4f}</td>
<td style="color:{lepiej(on['brier12'], os_['brier12'], True)}"><b>{on['brier12']:.4f}</b></td></tr>"""
    for (nazwa, s), (_, s0) in zip(on["strategie"], os_["strategie"]):
        por += (f"<tr><td>{nazwa}: wygrane</td><td>{s0['proc']:.1f}% ({s0['n']})</td>"
                f"<td style='color:{lepiej(s['proc'], s0['proc'])}'><b>{s['proc']:.1f}% ({s['n']})</b></td></tr>"
                f"<tr><td>{nazwa}: wynik z podatkiem</td><td>{s0['zysk_pod']:+.0f} zł</td>"
                f"<td style='color:{lepiej(s['zysk_pod'], s0['zysk_pod'])}'><b>{s['zysk_pod']:+.0f} zł</b></td></tr>")
    karty = ""
    for nazwa, s in on["strategie"]:
        kol = "#00b050" if s["zysk_pod"] >= 0 else "#e0533d"
        karty += f"""<div class="k"><h3>{nazwa}</h3><div class="g">
<span>Kuponów</span><b>{s['n']}</b><span>Wygrane</span><b>{s['traf']} ({s['proc']:.1f}%)</b>
<span>Średni kurs</span><b>{s['sr_kurs']:.2f}</b><span>Postawiono</span><b>{s['postawiono']:.0f} zł</b>
<span>Wypłaty</span><b>{s['zwrot']:.0f} zł</b><span>Wynik bez podatku</span><b>{s['zysk']:+.0f} zł (ROI {s['roi']:+.1f}%)</b>
<span>Wynik z podatkiem 12%</span><b style="color:{kol}">{s['zysk_pod']:+.0f} zł</b></div>
<p class="m">Bilans z podatkiem, kupon po kuponie:</p>{wykres(s['krzywa'])}</div>"""
    kal_rows = ""
    for od_ in range(50, 100, 10):
        xs = [(p, t) for _, p, t in on["pary"] if od_ / 100 <= p < (od_ + 10) / 100]
        if xs:
            kal_rows += (f"<tr><td>{od_}-{od_ + 10}%</td><td>{len(xs)}</td><td>{sum(p for p, _ in xs) / len(xs) * 100:.1f}%</td>"
                         f"<td><b>{sum(t for _, t in xs) / len(xs) * 100:.1f}%</b></td></tr>")
    wiersze_typ = "".join(
        f"<tr><td>{m['data'].strftime('%d.%m')}</td><td>{m['h']} &ndash; {m['g']} <span class='m'>{m['liga']}</span></td>"
        f"<td>{m['wynik']}</td><td>{x['typ']}</td><td>{x['p'] * 100:.0f}%</td><td>{x['kurs']:.2f}</td>"
        f"<td>{'&#x2705;' if x['traf'] else '&#x274C;'}</td></tr>" for m, x in reversed(on["wybrane"]))
    og = on["ogolem"]
    og_txt = f"{sum(x['traf'] for x in og)}/{len(og)} ({sum(x['traf'] for x in og) / len(og) * 100:.1f}%)" if og else "-"
    zm_kal = (b_przed - b_po) / b_przed * 100 if b_przed else 0
    html = f"""<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Backtest</title><style>
:root{{--bg:#f4f6f9;--card:#fff;--txt:#1d2330;--mut:#6b7385;--lin:#e3e7ee}}
@media(prefers-color-scheme:dark){{:root{{--bg:#12151b;--card:#1b2029;--txt:#e8ebf1;--mut:#97a0b3;--lin:#2b313d}}}}
body{{margin:0;font:14px/1.45 system-ui,Segoe UI,Arial;background:var(--bg);color:var(--txt)}}main{{max-width:1000px;margin:0 auto;padding:16px}}
.k{{background:var(--card);border:1px solid var(--lin);border-radius:12px;padding:14px 16px;margin-bottom:16px}}
.k h3{{margin:0 0 8px;font-size:16px}}.g{{display:grid;grid-template-columns:1fr auto;gap:4px 16px;max-width:460px}}.g b{{text-align:right}}
.m{{color:var(--mut);font-size:12px}}table{{width:100%;border-collapse:collapse}}td,th{{padding:6px 8px;border-bottom:1px solid var(--lin);text-align:left}}
th{{font-size:11px;color:var(--mut);text-transform:uppercase}}a{{color:#4a7bd0}}</style></head><body><main>
<p><a href="index.html">&larr; Wróć do prognoz</a></p>
<h1 style="font-size:20px">Backtest: {len(nowe)} meczów ({od} &ndash; {do})</h1>
<p class="m">Każda prognoza policzona tylko z danych sprzed meczu. Stawka 100 zł na kupon. Kursy: średnie kursy rynku z football-data
(tylko 1X2 i gole 2.5). Próg prawdopodobieństwa {a.min_proc:.0f}&ndash;{a.max_proc:.0f}%. Wygenerowano {datetime.now():%d.%m.%Y %H:%M}.</p>
<div class="k"><h3>Stary model vs nowy model</h3>
<p class="m">Nowy = mieszanie z kursami rynku (waga modelu {MODEL['waga_modelu']:.0%}), świeższe mecze ważniejsze
(połowa wagi po {MODEL['polowa'] or '-'} dniach), poprawka na remisy (rho {MODEL['rho']}), sędzia przy kartkach.
Zielone = nowy lepszy.</p>
<table><tr><th></th><th>Stary</th><th>Nowy</th></tr>{por}</table>
<p class="m">Błąd prognoz (Brier) to najuczciwsza miara: im mniejszy, tym trafniejsze procenty. Wynik w zł na 200 meczach
w dużej mierze zależy od szczęścia.</p></div>
<div class="k"><h3>Kalibracja procentów</h3>
<p>Sprawdzona uczciwie: nauczona na starszej połowie meczów, sprawdzona na nowszej. Błąd: {b_przed:.4f} &rarr; <b>{b_po:.4f}</b>
({'poprawa' if zm_kal > 0 else 'pogorszenie'} o {abs(zm_kal):.1f}%).</p>
<p class="m">{'Kalibracja pomaga, więc dzisiejsze prognozy na stronie są nią poprawione.' if kal_wlaczona else
  'Kalibracja nie pomogła, więc jest wyłączona: procenty na stronie pochodzą prosto z modelu.'}</p>
<table><tr><th>Przedział</th><th>Typów</th><th>Model mówił średnio</th><th>Weszło naprawdę</th></tr>{kal_rows}</table></div>
<h2 style="font-size:17px">Nowy model &mdash; szczegóły</h2>
{karty}
<div class="k"><h3>Najpewniejszy typ meczu ogółem (też rożne, kartki, strzały)</h3><p>Trafione: <b>{og_txt}</b> <span class="m">(bez kursów, więc bez wyniku w zł)</span></p></div>
<div class="k"><h3>Typy z pierwszej strategii</h3><div style="overflow-x:auto"><table><tr><th>Data</th><th>Mecz</th><th>Wynik</th><th>Typ</th><th>Szansa</th><th>Kurs</th><th></th></tr>{wiersze_typ}</table></div></div>
</main></body></html>"""
    with open(sciezka_html, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Zapisano raport backtestu: {sciezka_html}")
    return sciezka_html


# ---------- WYNIKI Z ESPN (bez klucza, bez limitów) ----------
ESPN_LIGI = {"E0": "eng.1", "E1": "eng.2", "SP1": "esp.1", "I1": "ita.1", "D1": "ger.1", "F1": "fra.1",
             "N1": "ned.1", "P1": "por.1", "B1": "bel.1", "T1": "tur.1", "SC0": "sco.1", "G1": "gre.1",
             "POL": "pol.1", "ARG": "arg.1", "BRA": "bra.1", "AUT": "aut.1", "DNK": "den.1", "SWZ": "sui.1",
             "NOR": "nor.1", "SWE": "swe.1", "ROU": "rou.1", "LM": "uefa.champions", "LE": "uefa.europa",
             "LK": "uefa.europa.conf", "FAC": "eng.fa", "EFL": "eng.league_cup", "CIT": "ita.coppa_italia",
             "DFB": "ger.dfb_pokal", "CDR": "esp.copa_del_rey", "CDF": "fra.coupe_de_france"}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"


def espn_mecze(cache, kod, dzien):
    """Rozegrane mecze ligi z danego dnia (dzień lokalny; pytamy też o dzień wcześniej - ESPN liczy w UTC)."""
    liga = ESPN_LIGI.get(kod)
    if not liga:
        return []
    d = datetime.strptime(dzien, "%d/%m/%Y")
    k = f"espn|{liga}|{d:%Y%m%d}"
    dane = cache.get(k, 1)
    if dane is None:
        zdarzenia = []
        for dd in (d, d - timedelta(days=1)):          # ESPN liczy dni w UTC - sprawdzamy też dzień wcześniej
            try:
                j, _ = pobierz_json(f"{ESPN}/{liga}/scoreboard?dates={dd:%Y%m%d}")
                zdarzenia += j.get("events", [])
            except Exception as e:
                print(f"  ESPN {liga} {dd:%d.%m}: nie pobrano ({e})")
        if not zdarzenia:
            return cache.get(k) or []
        dane = []
        for ev in zdarzenia:
            for c in ev.get("competitions", [])[:1]:
                st = ((c.get("status") or ev.get("status") or {}).get("type") or {})
                druz = {x.get("homeAway"): x for x in c.get("competitors", [])}
                if "home" not in druz or "away" not in druz:
                    continue
                dane.append({"id": ev.get("id"), "h": druz["home"]["team"].get("displayName", ""),
                             "g": druz["away"]["team"].get("displayName", ""),
                             "hg": druz["home"].get("score"), "ag": druz["away"].get("score"),
                             "koniec": st.get("state") == "post" or bool(st.get("completed"))})
        cache.set(k, dane)
    return dane


def espn_statystyki(cache, kod, ev_id, j=None):
    k = f"espn|st2|{ev_id}"          # st2: poprawiony odczyt strzałów (wcześniej nadpisywały je karne)
    st = cache.get(k)
    if st:
        return st
    if j is None:
        try:
            j, _ = pobierz_json(f"{ESPN}/{ESPN_LIGI[kod]}/summary?event={ev_id}")
        except Exception:
            return {}
    st = {}
    for t in (j.get("boxscore") or {}).get("teams", []):
        strona = "H" if t.get("homeAway") == "home" else "A"
        # dokładne nazwy statystyk ESPN (np. "penaltyKickShots" nie może nadpisać strzałów)
        mapa = {"woncorners": "C", "foulscommitted": "F", "yellowcards": "Y", "redcards": "R",
                "totalshots": "S", "shotsontarget": "ST"}
        mapa_et = {"corner kicks": "C", "fouls": "F", "yellow cards": "Y", "red cards": "R",
                   "shots": "S", "shots on target": "ST", "on target": "ST", "on goal": "ST"}
        for s_ in t.get("statistics", []):
            kl = mapa.get(str(s_.get("name", "")).lower()) or mapa_et.get(str(s_.get("label", "")).strip().lower())
            if not kl:
                continue
            try:
                v = float(str(s_.get("displayValue", "")).split()[0].replace("%", ""))
            except (ValueError, IndexError):
                continue
            st[("H" if strona == "H" else "A") + kl] = int(v)
    if st:
        cache.set(k, st)
    return st


ESPN_STAT = {"licznik": 0, "limit": 500}
KOL_ESPN = ("HC", "AC", "HY", "AY", "HR", "AR", "HS", "AS", "HST", "AST", "HF", "AF")


def uzupelnij_z_espn(cache, kod, mecze, dni_wstecz=150):
    """Ligi z plików /new/ nie mają rożnych, kartek i strzałów - dociągamy je z ESPN (każdy mecz raz, z pauzami)."""
    slug = ESPN_LIGI.get(kod)
    if not slug or kod == "POL":
        return 0
    k = f"espn|teams|{slug}"
    druzyny = cache.get(k, 24 * 7)
    if druzyny is None:
        try:
            j = _espn(f"{ESPN}/{slug}/teams")
            druzyny = [[t["team"]["id"], t["team"].get("displayName", "")]
                       for t in (((j.get("sports") or [{}])[0].get("leagues") or [{}])[0].get("teams") or [])]
            cache.set(k, druzyny)
        except Exception as e:
            print(f"  {NAZWY.get(kod, kod)}: ESPN - brak listy drużyn ({e})")
            return 0
    granica = (date.today() - timedelta(days=dni_wstecz)).isoformat()
    zdarzenia = {}                                     # id meczu -> (data, nazwa drużyny z ESPN)
    for tid, nazwa in druzyny:
        for dt, ev_id, _ in espn_ostatnie(cache, [slug], tid, 60):
            if dt >= granica:
                zdarzenia.setdefault(ev_id, (dt, nazwa))
    # wiersze z football-data bez statystyk, po dacie
    po_dacie = {}
    for w, _ in mecze:
        if num(w, "HC") is None:
            po_dacie.setdefault(data_meczu(w).date().isoformat(), []).append(w)
    pasuje = lambda a, b: bool(znajdz(a, {normalizuj(b): 1}))
    uzup = 0
    for ev_id, (dt, nazwa) in sorted(zdarzenia.items(), key=lambda x: x[1][0], reverse=True):
        d0 = date.fromisoformat(dt)
        kand = [w for dd in (d0, d0 - timedelta(days=1), d0 + timedelta(days=1))
                for w in po_dacie.get(dd.isoformat(), []) if num(w, "HC") is None
                and (pasuje(w["HomeTeam"], nazwa) or pasuje(w["AwayTeam"], nazwa))]
        if len(kand) != 1:
            continue
        st = cache.get(f"espn|st|{ev_id}")
        if not st and not cache.get(f"espn|stbrak|{ev_id}"):
            if ESPN_STAT["licznik"] >= ESPN_STAT["limit"] or ESPN_ZAW["stop"]:
                continue
            ESPN_STAT["licznik"] += 1
            try:
                j = _espn(f"{ESPN}/{slug}/summary?event={ev_id}", pauza=(0.1, 0.25))   # pauza + kontrola blokady
                ESPN_ZAW["licznik"] -= 1        # nie zjadamy limitu zawodników
            except Exception:
                continue
            st = espn_statystyki(cache, kod, ev_id, j)
            if not st:
                cache.set(f"espn|stbrak|{ev_id}", 1)   # ESPN nie ma statystyk tego meczu - nie pytamy ponownie
        if st and "HC" in st:
            for kol in KOL_ESPN:
                if kol in st and num(kand[0], kol) is None:
                    kand[0][kol] = str(st[kol])
            uzup += 1
    return uzup


def napraw_strzaly(historia, surowe, cache, limit=400):
    """Jednorazowo: ponowne rozliczenie typów na strzały (stary odczyt z ESPN brał strzały z karnych)."""
    czy_strz = lambda sp: sp and (sp[0] in ("strzaly", "celne") or (sp[0] == "dr" and sp[1] in ("strzaly", "celne")))
    import re
    wz = re.compile(r"^(?:(.+?): )?(strzały celne|strzały) (powyżej|poniżej) ([0-9.]+)$", re.I)

    def spec_z_tekstu(e, t):          # skrócone wpisy nie mają "spec" - odtwarzamy go z nazwy typu
        m = wz.match(t.get("typ", ""))
        if not m:
            return None
        co = "celne" if "celne" in m.group(2).lower() else "strzaly"
        zn, lin = (">" if m.group(3).lower() == "powyżej" else "<"), float(m.group(4))
        if not m.group(1):
            return (co, zn, lin)
        strona = "H" if m.group(1) == e.get("hp") else "A" if m.group(1) == e.get("gp") else None
        return ("dr", co, zn, lin, strona) if strona else None
    ile, zmienione, pobrane = 0, 0, 0
    for e in historia.values():
        if e.get("strz2") or "wynik" not in e:
            continue
        typy_s = []
        for t in e.get("typy", []):
            sp = t.get("spec") or (spec_z_tekstu(e, t) if t.get("rk") == "strzaly" else None)
            if czy_strz(sp):
                typy_s.append((t, sp))
        if not typy_s:
            e["strz2"] = 1
            continue
        wiersz = None
        for x, _ in surowe.get(e["kod"], []):
            if (x.get("Date") and data_meczu(x).strftime("%d/%m/%Y") == e["data"]
                    and normalizuj(x["HomeTeam"]) == normalizuj(e["h"]) and normalizuj(x["AwayTeam"]) == normalizuj(e["g"])
                    and num(x, "HS") is not None):
                wiersz = dict(x)
                break
        if wiersz is None and (e.get("zrodlo") or "ESPN").startswith("ESPN") and e["kod"] in ESPN_LIGI:
            if pobrane >= limit:
                continue                      # dokończymy przy następnym odświeżeniu
            pobrane += 1
            try:
                wiersz = wynik_espn(cache, e)
            except Exception:
                wiersz = None
        if wiersz and num(wiersz, "HS") is not None:
            wiersz["HomeTeam"], wiersz["AwayTeam"] = e["h"], e["g"]
            for t, sp in typy_s:
                r = trafia(wiersz, e["h"], tuple(sp))
                if r is not None and r != t.get("traf"):
                    t["traf"] = r
                    zmienione += 1
        e["strz2"] = 1
        ile += 1
    if ile:
        print(f"  Naprawa rozliczeń strzałów: sprawdzono {ile} meczów, poprawiono {zmienione} typów (ESPN: {pobrane} zapytań)")


def espn_id_rozegranego(cache, e):
    gotowe = [m for m in espn_mecze(cache, e["kod"], e["data"]) if m["koniec"]]
    pasuje = lambda a, b: bool(znajdz(a, {normalizuj(b): 1}))
    pelne = [m for m in gotowe if pasuje(e["hp"], m["h"]) and pasuje(e["gp"], m["g"])] or \
        [m for m in gotowe if pasuje(e["hp"], m["h"]) or pasuje(e["gp"], m["g"])]
    return pelne[0]["id"] if len(pelne) == 1 else None


def rozlicz_zawodnika(cache, e, ev_id, spec):
    """True/False = typ na zawodnika wszedł/nie wszedł; 'zwrot' = nie zagrał; None = brak danych."""
    _, imie, pole, prog, strona = spec
    liga = ESPN_LIGI[e["kod"]]
    m = espn_gracze(cache, liga, ev_id)
    if not m or len(m) < 2:
        return None
    tid = ((m.get("_info") or {}).get("strony") or {}).get(strona)
    druz = m.get(tid) if tid else None
    kandydaci = [druz] if druz else [v for k, v in m.items() if k != "_info"]
    for d_ in kandydaci:
        w = (d_.get("gracze") or {}).get(imie)
        if w is not None:
            if pole == "tk":
                tid_ = next((k for k, v in m.items() if v is d_), None)
                o = espn_odbiory(cache, liga, ev_id, tid_, w.get("aid"))
                return None if o is None else o["tk"] >= prog
            if w.get(pole) is None:
                return None
            return w[pole] >= prog
    return "zwrot"


def wynik_espn(cache, e):
    gotowe = [m for m in espn_mecze(cache, e["kod"], e["data"])
              if m["koniec"] and m["hg"] not in (None, "") and m["ag"] not in (None, "")]
    pasuje = lambda a, b: bool(znajdz(a, {normalizuj(b): 1}))
    pelne = [m for m in gotowe if pasuje(e["hp"], m["h"]) and pasuje(e["gp"], m["g"])]
    if not pelne:      # nazwa jednej drużyny inna - wystarczy druga, jeśli tego dnia grała tylko raz
        pelne = [m for m in gotowe if pasuje(e["hp"], m["h"]) or pasuje(e["gp"], m["g"])]
        pelne = pelne if len(pelne) == 1 else []
    for m in pelne[:1]:
        if True:
            w = {"FTHG": m["hg"], "FTAG": m["ag"], "_espn": m["id"]}
            st = espn_statystyki(cache, e["kod"], m["id"])
            for kl, col in (("C", "C"), ("Y", "Y"), ("R", "R"), ("S", "S"), ("ST", "ST"), ("F", "F")):
                for strona in ("H", "A"):
                    if strona + kl in st:
                        w[strona + col] = st[strona + kl]
            if "HY" in w and "HR" not in w:
                w["HR"], w["AR"] = 0, 0
            return w
    return None


# ---------- ZAWODNICY Z ESPN (bez klucza, bez limitu dziennego) ----------
ESPN_ZAW = {"licznik": 0, "limit": 1500, "odb": 0, "odb_limit": 1200, "stop": False}
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/soccer/leagues"
POZ_BEZ_ODBIOROW = {"G", "GK", "F", "CF", "ST", "LF", "RF", "SUB"}


def _espn(url, pauza=(0.15, 0.35)):
    """Spokojne pobieranie z ESPN: krótka losowa pauza, a przy oznakach blokady koniec na to odświeżenie."""
    import random
    import time
    import urllib.error
    if ESPN_ZAW["stop"]:
        raise RuntimeError("ESPN wstrzymany na to odświeżenie")
    time.sleep(random.uniform(*pauza))
    ESPN_ZAW["licznik"] += 1
    try:
        j, _ = pobierz_json(url)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 503):
            ESPN_ZAW["stop"] = True
            print(f"  [zawodnicy] ESPN odpowiada {e.code} - przerywam pobieranie do następnego odświeżenia")
        raise
    return j


def espn_odbiory(cache, liga, ev_id, tid, aid):
    """Odbiory, przechwyty i dokładne minuty zawodnika z jednego meczu (pobierane raz i zapamiętywane)."""
    k = f"espn|tk|{ev_id}|{aid}"
    d = cache.get(k)
    if d is not None or not aid or not tid:
        return d
    if ESPN_ZAW["odb"] >= ESPN_ZAW["odb_limit"] or ESPN_ZAW["stop"]:
        return None
    ESPN_ZAW["odb"] += 1
    try:
        j = _espn(f"{ESPN_CORE}/{liga}/events/{ev_id}/competitions/{ev_id}/competitors/{tid}/roster/{aid}/statistics/0",
                  pauza=(0.3, 0.7))
    except Exception:
        return None
    st = {}
    for c in (j.get("splits") or {}).get("categories", []):
        for x in c.get("stats", []):
            st[x.get("name")] = x.get("value") or 0
    if "totalTackles" not in st:
        return None
    d = {"tk": int(st.get("totalTackles", 0)), "it": int(st.get("interceptions", 0)), "min": int(st.get("minutes", 0))}
    cache.set(k, d)
    return d


def espn_ids_meczu(cache, kod, data, h, g):
    """(slug ligi, id gospodarza, id gościa) w ESPN dla meczu z terminarza."""
    liga = ESPN_LIGI.get(kod)
    if not liga or not data:
        return None
    d = datetime.strptime(data, "%d/%m/%Y")
    pasuje = lambda a, b: bool(znajdz(a, {normalizuj(b): 1}))
    for dd in (d, d - timedelta(days=1), d + timedelta(days=1)):
        k = f"espn|sb|{liga}|{dd:%Y%m%d}"
        ev = cache.get(k, 12)
        if ev is None:
            if ESPN_ZAW["licznik"] >= ESPN_ZAW["limit"]:
                return None
            try:
                j = _espn(f"{ESPN}/{liga}/scoreboard?dates={dd:%Y%m%d}")
            except Exception:
                continue
            ev = []
            for e in j.get("events", []):
                c = {x.get("homeAway"): x["team"] for x in (e.get("competitions") or [{}])[0].get("competitors", [])}
                if "home" in c and "away" in c:
                    ev.append([c["home"]["id"], c["home"].get("displayName", ""), c["away"]["id"], c["away"].get("displayName", "")])
            cache.set(k, ev)
        traf = [e for e in ev if pasuje(h, e[1]) and pasuje(g, e[3])] or \
               [e for e in ev if pasuje(h, e[1]) or pasuje(g, e[3])]
        if len(traf) == 1:
            return liga, traf[0][0], traf[0][2]
    return None


def espn_ostatnie(cache, ligi, tid, n=6):
    """Ostatnie rozegrane mecze drużyny (w podanych rozgrywkach): [(data, id meczu, slug)] od najnowszego."""
    wszystkie = {}
    for liga in ligi:
        k = f"espn|sch|{liga}|{tid}"
        lst = cache.get(k, 12)
        if lst is None:
            if ESPN_ZAW["licznik"] >= ESPN_ZAW["limit"]:
                lst = cache.get(k) or []
            else:
                try:
                    j = _espn(f"{ESPN}/{liga}/teams/{tid}/schedule")
                    lst = [[e["date"][:10], e["id"], liga] for e in j.get("events", [])
                           if ((e.get("competitions") or [{}])[0].get("status") or {}).get("type", {}).get("completed")]
                    cache.set(k, lst)
                except Exception:
                    lst = cache.get(k) or []
        for x in lst:
            wszystkie[x[1]] = x
    return sorted(wszystkie.values(), reverse=True)[:n]


def espn_gracze(cache, liga, ev_id):
    """{id drużyny: {"gole": n, "gracze": {nazwisko: występ}}} z jednego meczu."""
    k = f"espn|pl3|{ev_id}"
    d = cache.get(k)
    if d is not None:
        return d
    if ESPN_ZAW["licznik"] >= ESPN_ZAW["limit"]:
        return None
    try:
        j = _espn(f"{ESPN}/{liga}/summary?event={ev_id}")
    except Exception:
        return None
    gole, info = {}, {"strony": {}, "nazwy": {}, "data": ""}
    hc = ((j.get("header") or {}).get("competitions") or [{}])[0]
    info["data"] = (hc.get("date") or "")[:10]
    for c in hc.get("competitors", []):
        tid_ = str(c.get("id") or (c.get("team") or {}).get("id"))
        info["strony"]["H" if c.get("homeAway") == "home" else "A"] = tid_
        info["nazwy"][tid_] = (c.get("team") or {}).get("displayName", "")
        try:
            gole[tid_] = int(c.get("score"))
        except (TypeError, ValueError):
            pass
    d = {"_info": info}
    for t in j.get("rosters", []):
        tid = str((t.get("team") or {}).get("id"))
        gracze = {}
        for p in t.get("roster", []):
            st = {s_.get("name"): s_.get("value") or 0 for s_ in p.get("stats", [])}
            if p.get("starter"):
                mins = 65 if p.get("subbedOut") else 90
            elif p.get("subbedIn"):
                mins = 15 if p.get("subbedOut") else 25
            else:
                continue                     # nie grał
            gracze[(p.get("athlete") or {}).get("displayName", "?")] = {
                "min": mins, "gol": int(st.get("totalGoals", 0)), "as": int(st.get("goalAssists", 0)),
                "sot": int(st.get("shotsOnTarget", 0)), "sh": int(st.get("totalShots", 0)),
                "kar": int(st.get("yellowCards", 0)) + int(st.get("redCards", 0)),
                "fc": int(st.get("foulsCommitted", 0)), "fs": int(st.get("foulsSuffered", 0)),
                "aid": str((p.get("athlete") or {}).get("id") or ""),
                "poz": ((p.get("position") or {}).get("abbreviation") or "").upper()}
        if gracze:
            d[tid] = {"gole": gole.get(tid), "gracze": gracze}
    if len(d) > 1:
        cache.set(k, d)
    return d


# ---------- KONTUZJE ----------
# Premier League: oficjalna lista (kontuzja + przewidywany powrót). Inne ligi nie mają darmowej listy kontuzji,
# więc patrzymy, ile ostatnich meczów drużyny zawodnik opuścił (sprawdzone na 2119 meczach: po 2 opuszczonych
# gra w następnym tylko w 34% przypadków, po 1 - w 60%, bez opuszczonych - w 86%).
FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FPL_NAZWY = {"Man Utd": "Man United", "Spurs": "Tottenham"}
URAZY = {"thigh": "uraz uda", "hamstring": "uraz mięśnia dwugłowego", "knee": "uraz kolana", "ankle": "uraz kostki",
         "calf": "uraz łydki", "groin": "uraz pachwiny", "foot": "uraz stopy", "toe": "uraz palca u stopy",
         "back": "uraz pleców", "shoulder": "uraz barku", "hip": "uraz biodra", "muscle": "uraz mięśniowy",
         "muscular": "uraz mięśniowy", "head": "uraz głowy", "concussion": "wstrząśnienie mózgu", "ill": "choroba",
         "illness": "choroba", "achilles": "uraz ścięgna Achillesa", "knock": "stłuczenie", "wrist": "uraz nadgarstka",
         "hand": "uraz ręki", "arm": "uraz ręki", "rib": "uraz żeber", "leg": "uraz nogi", "quad": "uraz uda",
         "suspended": "zawieszony", "suspension": "zawieszony", "fitness": "brak formy meczowej"}


def kontuzje_pl(cache):
    """{znormalizowana drużyna: [{"imie": set słów, "naz": tekst, "st": status, "opis":, "wraca": "RRRR-MM-DD"|None, "sz": %}]}"""
    k = "fpl|kontuzje"
    d = cache.get(k, 3)
    if d is None:
        try:
            j, _ = pobierz_json(FPL_URL, {"User-Agent": "Mozilla/5.0"})
            dr = {t["id"]: FPL_NAZWY.get(t["name"], t["name"]) for t in j["teams"]}
            d = {}
            for e in j["elements"]:
                if e.get("status") not in ("i", "d", "s", "n"):
                    continue
                d.setdefault(normalizuj(dr[e["team"]]), []).append(
                    {"pelne": f'{e["first_name"]} {e["second_name"]}', "web": e["web_name"], "st": e["status"],
                     "news": e.get("news") or "", "sz": e.get("chance_of_playing_next_round"), "min": e.get("minutes") or 0})
            cache.set(k, d)
            print(f"  Kontuzje Premier League: {sum(map(len, d.values()))} zawodników")
        except Exception as e:
            print(f"  Kontuzje Premier League: nie pobrano ({e})")
            d = cache.get(k, 48) or {}
    return d


def _slowa(t):
    import unicodedata
    t = "".join({"ø": "o", "ł": "l", "đ": "d", "ß": "ss", "æ": "ae"}.get(c, c) for c in t.lower())
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return {x for x in "".join(c if c.isalnum() else " " for c in t).split() if len(x) > 1}


def opis_kontuzji(e, dzien):
    """(opis po polsku, czy raczej nie zagra) dla meczu w danym dniu."""
    import re
    n = e["news"].lower()
    opis = next((v for k, v in URAZY.items() if re.search(rf"\b{k}\b", n)), "zawieszony" if e["st"] == "s" else "niedostępny" if e["st"] == "n" else "uraz")
    m = re.search(r"(?:back|until) ([0-9]{1,2}) ([a-z]{3})", n)
    wraca = None
    if m:
        mies = "jan feb mar apr may jun jul aug sep oct nov dec".split()
        if m[2] in mies:
            nr = mies.index(m[2]) + 1
            rok = dzien.year + (1 if nr < dzien.month - 6 else -1 if nr > dzien.month + 6 else 0)
            try:
                wraca = date(rok, nr, int(m[1]))
            except ValueError:
                pass
    if wraca:
        opis += f", powrót ok. {wraca.strftime('%d.%m')}"
    if e["st"] == "d":
        return opis + (f", {e['sz']}% szans na grę" if e.get("sz") is not None else ""), (e.get("sz") or 50) <= 25
    return opis, not (wraca and wraca <= dzien)


def nieobecni(cache, nazwa, pl, dzien, ost_mecze):
    """ost_mecze: [(data 'RRRR-MM-DD', {zawodnik: występ})] od najnowszego. Zwraca {zawodnik: [opis, czy_nie_zagra]}."""
    wyn = {}
    wyst = {}
    for i, (dt, gr) in enumerate(ost_mecze):
        for imie, w in gr.items():
            wyst.setdefault(imie, []).append((i, dt, w["min"]))
    for imie, x in wyst.items():
        opuscil = x[0][0]
        if opuscil and len(x) >= 3 and sum(1 for z in x[:5] if z[2] >= 45) >= 3:
            wyn[imie] = [f"nie grał w {'ostatnim meczu' if opuscil == 1 else f'{opuscil} ostatnich meczach'} drużyny", opuscil >= 2]
    if pl:
        lista = kontuzje_pl(cache)
        kl = znajdz(nazwa, lista) if lista else None
        for e in (lista.get(kl) or []) if kl else []:
            pelne, web = _slowa(e["pelne"] + " " + e["web"]), _slowa(e["web"])
            kand = [i for i in wyst if len(_slowa(i) & pelne) >= 2] or [i for i in wyst if web and web <= _slowa(i)]
            if len(kand) > 1:
                continue                       # nie wiadomo, o kogo chodzi
            if not kand and e["min"] < 180:
                continue                       # prawie nie gra - nie zaśmiecamy listy
            opis, out = opis_kontuzji(e, dzien)
            wyn[kand[0] if kand else e["pelne"]] = [opis, out]
    return wyn


def zawodnicy_espn(cache, kod, data, h, g, lam_h, lam_a, ligi_dom=None, ile=10):
    """Typy na zawodników z danych ESPN. None = ESPN nie zna tego meczu (wtedy próbujemy API-Football)."""
    ids = espn_ids_meczu(cache, kod, data, h, g)
    if not ids:
        return None, None
    liga, hid, gid = ids
    ligi_dom = ligi_dom or {}
    dane, lab = [], {}
    dzien_m = data_meczu({"Date": data}).date()
    for nazwa, tid, lam, strona in ((h, hid, lam_h, "H"), (g, gid, lam_a, "A")):
        wiersze = {}
        ligi = [liga] + [ESPN_LIGI[k] for k in ligi_dom.get(nazwa, []) if k in ESPN_LIGI and ESPN_LIGI[k] != liga]
        gole_druz, gracze, n = [], {}, 0
        ost_mecze = []
        for dt, ev_id, sl in espn_ostatnie(cache, ligi, tid, ile):
            m = espn_gracze(cache, sl, ev_id)
            if not m or str(tid) not in m:
                continue
            n += 1
            ost_mecze.append((dt, m[str(tid)]["gracze"]))
            inf = m.get("_info") or {}
            dom = (inf.get("strony") or {}).get("H") == str(tid)
            rywal = next((v for k_, v in (inf.get("nazwy") or {}).items() if k_ != str(tid)), "?")
            if m[str(tid)].get("gole") is not None:
                gole_druz.append(m[str(tid)]["gole"])
            for imie, w in m[str(tid)]["gracze"].items():
                w = dict(w)
                w["_ev"], w["_sl"] = ev_id, sl
                gracze.setdefault(imie, []).append(w)
                wiersze.setdefault(imie, []).append(
                    [f"{dt[8:10]}.{dt[5:7]}.{dt[2:4]}", rywal, dom, w["gol"], w["as"], w["sh"], w["sot"], w["kar"],
                     w["fc"], w["fs"], w["min"], None, None])
        brak = nieobecni(cache, nazwa, kod == "E0" or "E0" in ligi_dom.get(nazwa, []), dzien_m, ost_mecze)
        if brak:
            lab.setdefault("kont", {})[strona] = [[i, o, int(x)] for i, (o, x) in
                                                  sorted(brak.items(), key=lambda z: (-z[1][1], z[0]))]
        # odbiory: tylko regularnie grający obrońcy i pomocnicy (mniej zapytań, każdy mecz pobierany raz)
        for imie, wyst in gracze.items():
            if len(wyst) < 3 or sum(1 for w in wyst[:5] if w["min"] >= 45) < 3:
                continue
            poz = [w.get("poz", "") for w in wyst if w.get("poz") and w.get("poz") != "SUB"]
            if not poz or max(set(poz), key=poz.count) in POZ_BEZ_ODBIOROW:
                continue
            for i_, w in enumerate(wyst):
                o = espn_odbiory(cache, w["_sl"], w["_ev"], tid, w.get("aid"))
                w["tk"] = o["tk"] if o else None
                if o:
                    if o["min"]:
                        w["min"] = o["min"]
                    r_ = wiersze[imie][i_]
                    r_[10], r_[11], r_[12] = w["min"], o["tk"], o["it"]
        regularni = sorted(((imie, r) for imie, r in wiersze.items()
                            if len(r) >= 3 and sum(1 for x in r[:5] if x[10] >= 45) >= 2),
                           key=lambda z: -sum(x[10] for x in z[1]))[:16]
        if regularni:
            lab[strona] = regularni
        if n < 3:
            pow_ = "limit zapytań na to odświeżenie - dobierze następnym razem" \
                if ESPN_ZAW["licznik"] >= ESPN_ZAW["limit"] else "za mało"
            print(f"   [zawodnicy] {nazwa}: w ESPN {n} mecz(e) ze statystykami - {pow_}")
            continue
        # kto raczej nie zagra, nie dostaje typów; niepewny dostaje typ z ostrzeżeniem
        for imie, (opis, out) in brak.items():
            if out:
                gracze.pop(imie, None)
            else:
                for w in gracze.get(imie, []):
                    w["_uw"] = opis
        dane.append((nazwa, lam, strona, gole_druz, gracze))
    return typy_z_wystepow(h, g, dane), lab


# ---------- DZIENNIK TYPÓW I ROZLICZENIE ----------
def wczytaj_historie(sciezka):
    try:
        with open(sciezka, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def zapisz_historie(historia, sciezka):
    granica = datetime.now() - timedelta(days=365)
    historia = {k: v for k, v in historia.items()
                if datetime.strptime(v["data"], "%d/%m/%Y") >= granica}
    for v in historia.values():          # rozliczone mecze: tylko to, co potrzebne do statystyk (mniejszy plik)
        if v.get("koniec"):
            v["typy"] = [{k: t[k] for k in ("typ", "p", "p0", "kurs", "rk", "traf", "k0", "v0", "zwrot") if k in t}
                         for t in v["typy"] if t.get("traf") is not None]
    with open(sciezka, "w", encoding="utf-8") as f:
        json.dump(historia, f, ensure_ascii=False)
    return historia


def start_meczu(e):
    try:
        return datetime.strptime(f'{e["data"]} {e.get("godz") or "12:00"}', "%d/%m/%Y %H:%M")
    except ValueError:
        return None


def zapamietaj_typy(historia, kod, w, h, g, h_pokaz, g_pokaz, typy_do_zapisu):
    """Zapisuje typy pokazane przed meczem (nadpisuje do momentu rozpoczęcia meczu)."""
    e = {"kod": kod, "liga": NAZWY.get(kod, kod), "data": w.get("Date", ""), "godz": w.get("Time", ""),
         "h": h, "g": g, "hp": h_pokaz, "gp": g_pokaz, "typy": typy_do_zapisu}
    st = start_meczu(e)
    if not st or st <= datetime.now():
        return
    klucz = f'{kod}|{e["data"]}|{h_pokaz}|{g_pokaz}'
    stare = {t["typ"]: t for t in historia.get(klucz, {}).get("typy", [])}
    for t in e["typy"]:                 # pierwszy zauważony kurs (do sprawdzenia ruchu kursów - CLV)
        s = stare.get(t["typ"])
        t["k0"] = (s.get("k0") or s.get("kurs")) if s else t.get("kurs")
        t["v0"] = s.get("v0", s.get("v")) if s else t.get("v")
        if not t["k0"]:
            t["k0"] = t.get("kurs")
    historia[klucz] = e


def wyniki_fixturedownload(laduj_tekst, slug):
    """Rozegrane mecze z fixturedownload.com: tylko gole."""
    out = []
    try:
        t = laduj_tekst(f"https://fixturedownload.com/feed/json/{slug}", f"{slug}.json")
    except Exception:
        return out
    if not t or not t.lstrip().startswith("["):
        return out
    for m in json.loads(t):
        if m.get("HomeTeamScore") is None or m.get("AwayTeamScore") is None:
            continue
        try:
            d = datetime.strptime(m["DateUtc"].replace("Z", "").strip()[:16], "%Y-%m-%d %H:%M")
            d = d.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        except (KeyError, ValueError):
            continue
        out.append({"data": d.strftime("%d/%m/%Y"), "h": m.get("HomeTeam", ""), "g": m.get("AwayTeam", ""),
                    "hg": m["HomeTeamScore"], "ag": m["AwayTeamScore"]})
    return out


def statystyki_af(af, e):
    """Wynik i statystyki meczu z API-Football (gdy football-data jeszcze ich nie ma)."""
    dzien = datetime.strptime(e["data"], "%d/%m/%Y").strftime("%Y-%m-%d")
    lista = lista_dnia(af, dzien, 2)
    idx = {}
    for f in lista:
        idx.setdefault(normalizuj(f["teams"]["home"]["name"]), []).append(f)
    mecz = None
    for f in idx.get(znajdz(e["hp"], idx), []):
        if znajdz(e["gp"], {normalizuj(f["teams"]["away"]["name"]): 1}):
            mecz = f
    if not mecz:
        print(f"   [rozliczenie] API-Football: nie znaleziono {e['hp']} - {e['gp']} ({len(lista)} meczów {dzien})")
        return None
    stat = (mecz.get("fixture", {}).get("status", {}) or {}).get("short")
    if stat not in ("FT", "AET", "PEN"):
        print(f"   [rozliczenie] API-Football: {e['hp']} - {e['gp']} ma status {stat}")
        return None
    w = {"FTHG": (mecz.get("goals") or {}).get("home"), "FTAG": (mecz.get("goals") or {}).get("away")}
    ks = f"af|st|{mecz['fixture']['id']}"
    st = af.cache.get(ks)
    if not st:
        st = af.get(f"/fixtures/statistics?fixture={mecz['fixture']['id']}", zapisz=False) or []
        if st:                                   # pusta odpowiedź (statystyki jeszcze niegotowe) - nie zapamiętujemy
            af.cache.set(ks, st)
    mapa = {"Corner Kicks": ("HC", "AC"), "Yellow Cards": ("HY", "AY"), "Red Cards": ("HR", "AR"),
            "Total Shots": ("HS", "AS"), "Shots on Goal": ("HST", "AST")}
    for blok in st:
        dom = blok.get("team", {}).get("id") == mecz["teams"]["home"]["id"]
        for s in blok.get("statistics", []):
            if s.get("type") in mapa:
                w[mapa[s["type"]][0 if dom else 1]] = s.get("value") or 0
    return w


STATY_KOL = ("HC", "AC", "HY", "AY", "HR", "AR", "HS", "AS", "HST", "AST", "HF", "AF")


def zapisz_staty(e, wiersz):
    st = [None if num(wiersz, k) is None else int(num(wiersz, k)) for k in STATY_KOL]
    stare = e.get("st") or [None] * len(st)
    e["st"] = [n if n is not None else o for n, o in zip(st, stare)]
    if wiersz.get("_espn"):
        e["ev"] = wiersz["_espn"]


def zapisz_wyniki(historia, surowe, cache, sciezka, dni=45, dni_zaw=14):
    """wyniki.json: wyniki i statystyki rozegranych meczów - z tego strona rozlicza wklejone kupony."""
    granica, granica_z = datetime.now() - timedelta(days=dni), datetime.now() - timedelta(days=dni_zaw)
    idx = {}
    for kod, lista in surowe.items():
        for x, _ in lista:
            d = data_meczu(x)
            if d >= granica and num(x, "FTHG") is not None:
                idx[(kod, d.strftime("%d/%m/%Y"), normalizuj(x["HomeTeam"]), normalizuj(x["AwayTeam"]))] = x
    out, uzyte = [], set()
    for e in historia.values():
        d = start_meczu(e)
        if "wynik" not in e or not d or d < granica:
            continue
        k = (e["kod"], e["data"], normalizuj(e["h"]), normalizuj(e["g"]))
        uzyte.add(k)
        if k in idx and (not e.get("st") or None in e["st"]):
            zapisz_staty(e, idx[k])
        r = {"d": e["data"], "h": e["hp"], "g": e["gp"], "l": e["liga"], "w": e["wynik"], "s": e.get("st")}
        gr = cache.get(f"espn|pl3|{e['ev']}") if e.get("ev") and d >= granica_z else None
        if gr:
            r["z"] = {}
            for tid, blok in gr.items():
                if tid == "_info":
                    continue
                for imie, w in blok["gracze"].items():
                    tk = cache.get(f"espn|tk|{e['ev']}|{w.get('aid')}")
                    r["z"][imie] = [w.get(p) for p in ("gol", "as", "sh", "sot", "kar", "fc", "fs")] + [tk["tk"] if tk else None]
        out.append(r)
    for k, x in idx.items():                     # mecze naszych lig, dla których nie było typów
        if k not in uzyte:
            tmp = {}
            zapisz_staty(tmp, x)
            out.append({"d": k[1], "h": x["HomeTeam"].strip(), "g": x["AwayTeam"].strip(), "l": NAZWY.get(k[0], k[0]),
                        "w": f'{int(num(x, "FTHG"))}:{int(num(x, "FTAG"))}', "s": tmp["st"]})
    with open(sciezka, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wyniki do kuponów: {len(out)} meczów ({sum(1 for r in out if r.get('z'))} z zawodnikami) -> {sciezka}")


def rozlicz_historie(historia, surowe, wyniki_fd, af, cache=None):
    """Uzupełnia wynik i trafienia typów w zapisanych meczach."""
    teraz = datetime.now()
    ile_af = 0
    diag = {"do_rozliczenia": 0, "football-data": 0, "ESPN": 0, "API-Football": 0, "fixturedownload": 0, "brak": 0}
    brakujace = []
    for e in historia.values():
        if e.get("koniec"):
            continue
        st = start_meczu(e)
        if not st or teraz < st + timedelta(hours=2, minutes=15):
            continue
        diag["do_rozliczenia"] += 1
        wiersz, zrodlo = None, ""
        # 1) football-data: pełne statystyki
        for x, _ in surowe.get(e["kod"], []):
            if (x.get("Date") and data_meczu(x).strftime("%d/%m/%Y") == e["data"]
                    and normalizuj(x["HomeTeam"]) == normalizuj(e["h"])
                    and normalizuj(x["AwayTeam"]) == normalizuj(e["g"])):
                wiersz, zrodlo = dict(x), "football-data"
                break
        # 2) ESPN: wynik + rożne/kartki/strzały (bez klucza)
        if not wiersz and cache is not None:
            try:
                s_ = wynik_espn(cache, e)
            except Exception as ex:
                s_ = None
                print(f"  ESPN: błąd {ex}")
            if s_:
                wiersz, zrodlo = s_, "ESPN"
        # 3) API-Football: wynik + rożne/kartki/strzały
        if not wiersz and af and not af.wyczerpane and ile_af < 25:
            ile_af += 1
            s = statystyki_af(af, e)
            if s and s.get("FTHG") is not None:
                wiersz, zrodlo = s, "API-Football"
        # 3) fixturedownload: same gole
        if not wiersz:
            for m in wyniki_fd.get(e["kod"], []):
                if m["data"] == e["data"] and znajdz(e["hp"], {normalizuj(m["h"]): 1}) \
                        and znajdz(e["gp"], {normalizuj(m["g"]): 1}):
                    wiersz, zrodlo = {"FTHG": m["hg"], "FTAG": m["ag"]}, "fixturedownload (tylko gole)"
                    break
        if not wiersz:
            diag["brak"] += 1
            if len(brakujace) < 5:
                brakujace.append(f'{e["liga"]} {e["data"][:5]} {e["hp"]} - {e["gp"]}')
            if teraz > st + timedelta(days=4):
                e["koniec"] = True       # nie znaleziono wyniku - dajemy spokój
            continue
        diag[zrodlo.split(" ")[0]] = diag.get(zrodlo.split(" ")[0], 0) + 1
        wiersz["HomeTeam"], wiersz["AwayTeam"] = e["h"], e["g"]
        e["wynik"] = f'{int(float(wiersz["FTHG"]))}:{int(float(wiersz["FTAG"]))}'
        e["zrodlo"] = zrodlo
        zapisz_staty(e, wiersz)
        brak, brak_zaw = 0, 0
        ev_espn = wiersz.get("_espn")
        for t in e["typy"]:
            if t.get("traf") is not None or t.get("zwrot"):
                continue
            if t["spec"][0] == "zaw":
                r = None
                if cache is not None and e["kod"] in ESPN_LIGI:
                    try:
                        if not ev_espn:
                            ev_espn = espn_id_rozegranego(cache, e)
                        r = rozlicz_zawodnika(cache, e, ev_espn, t["spec"]) if ev_espn else None
                    except Exception as ex:
                        print(f"  ESPN zawodnicy: błąd {ex}")
                if r == "zwrot":
                    t["zwrot"] = True              # zawodnik nie zagrał - zakład zwykle zwracany
                    continue
                if r is None:
                    brak += 1
                    brak_zaw += 1
                else:
                    t["traf"] = bool(r)
                continue
            r = trafia(wiersz, e["h"], tuple(t["spec"]))
            if r is None:
                brak += 1
            else:
                t["traf"] = bool(r)
        # pełne dane albo minęły 4 dni -> zamykamy
        if not brak or teraz > st + timedelta(days=4) or (zrodlo == "football-data" and not brak_zaw):
            e["koniec"] = True
    zapisane = sum(1 for e in historia.values() if start_meczu(e) and start_meczu(e) < teraz)
    print(f"Rozliczanie: zapisanych rozegranych meczów {zapisane}, do rozliczenia teraz {diag['do_rozliczenia']}, "
          f"wyniki z: football-data {diag['football-data']}, ESPN {diag['ESPN']}, API-Football {diag['API-Football']}, "
          f"fixturedownload {diag['fixturedownload']}; bez wyniku {diag['brak']}"
          + (f" (np. {'; '.join(brakujace)})" if brakujace else "")
          + ("" if af else " | brak klucza API-Football") + (" | limit API-Football wyczerpany" if af and af.wyczerpane else ""))


def zapisz_rozliczenie(historia, sciezka):
    dane = []
    for e in historia.values():
        if "wynik" not in e:
            continue
        for t in e["typy"]:
            if t.get("traf") is None:
                continue
            dane.append({"id": f'{e["data"]}|{e["hp"]}|{e["gp"]}', "d": e["data"], "g": e.get("godz", ""),
                         "m": f'{e["hp"]} – {e["gp"]}', "l": e["liga"],
                         "w": e["wynik"], "t": t["typ"], "p": t["p"], "k": t.get("kurs"),
                         "r": t.get("rk", ""), "ok": t["traf"], "k0": t.get("k0"), "v0": t.get("v0")})
    oczekuje = sum(1 for e in historia.values() if "wynik" not in e)
    html = ROZLICZENIE.replace("__DANE__", json.dumps(dane, ensure_ascii=False)).replace("__PWA__", PWA_HEAD) \
        .replace("__CZAS__", datetime.now().strftime("%d.%m.%Y %H:%M")).replace("__CZEKA__", str(oczekuje))
    with open(sciezka, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Rozliczenie: {len(dane)} rozliczonych typów, {oczekuje} meczów czeka na wynik -> {sciezka}")


ROZLICZENIE = """<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rozliczenie typów</title>__PWA__<link href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700&family=Barlow:wght@400;500;600&display=swap" rel="stylesheet"><style>
:root{--bg:#EEF2F6;--card:#fff;--txt:#12233A;--mut:#5B6B80;--lin:#D6DEE8;--amber:#C98A12;--amber-t:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#0E1A2B;--card:#15243A;--txt:#E9EEF5;--mut:#8FA3BC;--lin:#23364F;--amber:#F2B33D;--amber-t:#1B1405}}
h1,h3{font-family:"Barlow Condensed","Arial Narrow",sans-serif}a{color:var(--amber)}
body{margin:0;font:15px/1.5 Barlow,system-ui,sans-serif;background:var(--bg);color:var(--txt)}main{max-width:1000px;margin:0 auto;padding:16px}
.k{background:var(--card);border:1px solid var(--lin);border-radius:12px;padding:14px 16px;margin-bottom:16px;overflow-x:auto}
.m{color:var(--mut);font-size:12px}table{width:100%;border-collapse:collapse}td,th{padding:6px 8px;border-bottom:1px solid var(--lin);text-align:left;white-space:nowrap}
th{font-size:11px;color:var(--mut);text-transform:uppercase}a{color:#4a7bd0}
.chipy{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}.chip{padding:6px 14px;border-radius:999px;border:1px solid var(--lin);background:var(--card);color:var(--txt);font-weight:600;cursor:pointer}
.chip.on{background:var(--amber);color:var(--amber-t);border-color:var(--amber)}.plus{color:#00b050;font-weight:700}@media(prefers-reduced-motion:no-preference){@keyframes we{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}@keyframes ods{from{clip-path:inset(0 100% 0 0)}to{clip-path:inset(0 0 0 0)}}
.k{animation:we .5s cubic-bezier(.2,.8,.2,1) both}.k:nth-of-type(n+4){animation-delay:.1s}.k svg{animation:ods 1.3s cubic-bezier(.3,.7,.2,1) both}.k tr:nth-child(-n+12){animation:we .4s cubic-bezier(.2,.8,.2,1) both}.k tr:nth-child(2){animation-delay:0.06s}.k tr:nth-child(3){animation-delay:0.09s}.k tr:nth-child(4){animation-delay:0.12s}.k tr:nth-child(5){animation-delay:0.15s}.k tr:nth-child(6){animation-delay:0.18s}.k tr:nth-child(7){animation-delay:0.21s}.k tr:nth-child(8){animation-delay:0.24s}.k tr:nth-child(9){animation-delay:0.27s}.k tr:nth-child(10){animation-delay:0.30s}.k tr:nth-child(11){animation-delay:0.33s}.k tr:nth-child(12){animation-delay:0.36s}}.chip{transition:background-color .18s,transform .12s}.chip:active{transform:scale(.96)}.k[id]>h3{cursor:pointer;user-select:none}.k[id]>h3::after{content:"▾";float:right;color:var(--mut)}.k.zwk>h3::after{content:"▸"}.k.zwk>:not(h3){display:none!important}.k:empty{display:none}#dni{flex-wrap:nowrap;overflow-x:auto;padding-bottom:4px}#dni .chip{flex:0 0 auto}.minus{color:#e0533d;font-weight:700}
</style></head><body><main>
<p><a href="index.html">&larr; Wróć do prognoz</a></p>
<h1 style="font-size:20px">Rozliczenie typów (stawka 100 zł na zdarzenie)</h1>
<p class="m">Typy zapisane przed meczem tak, jak pokazywała je strona, rozliczone z prawdziwymi wynikami. Aktualizacja: __CZAS__.
Mecze czekające na wynik: __CZEKA__.</p>
<div class="chipy" id="dni"></div>
<div class="chipy" id="rynki"></div>
<label class="m">Liga <select id="liga" style="padding:4px 8px;border-radius:6px"><option value="">wszystkie</option></select></label>
&nbsp; <label class="m"><input type="checkbox" id="pod"> uwzględnij podatek 12%</label>
<p class="m" id="opisKat"></p>
<div class="k" id="tab"></div>
<div class="k" id="strat"></div>
<div class="k" id="bilans"></div>
<div class="k" id="rynkiTab"></div>
<div class="k" id="ligiTab"></div>
<div class="k"><p class="m"><b>Jak czytać:</b> „Z kursem bukmachera” to prawdziwy wynik w zł (tylko typy, dla których był kurs:
1X2 i gole). „Szacunek” liczy wszystkie typy po kursie uczciwym pomniejszonym o typową marżę 7% &mdash; bukmacherzy dają podobne
kursy na rożne i kartki, ale to tylko przybliżenie. Najważniejsze: czy „weszło” zgadza się z „model mówił”.</p></div>
<div class="k" id="clv"></div>
<div class="k" id="lista"></div>
</main><script>
const D=__DANE__;
let DZ="",RY="";
const ts=d=>{const [a,b,c]=d.split("/").map(Number);return new Date(c,b-1,a).getTime()};
const daty=[...new Set(D.map(x=>x.d))].sort((a,b)=>ts(b)-ts(a));
dni.innerHTML='<button class="chip on" data-d="">Wszystkie dni</button>'+daty.map(d=>`<button class="chip" data-d="${d}">${d.slice(0,5).replace("/",".")} (${D.filter(x=>x.d===d).length})</button>`).join("");
const RN={"":"Wszystkie rynki",wynik:"Wynik",bramki:"Bramki",rozne:"Rożne",kartki:"Kartki",strzaly:"Strzały",faule:"Faule",zaw:"Zawodnicy",value:"&#x1F4B0; Value bety"};
rynki.innerHTML=Object.entries(RN).map(([k,v])=>`<button class="chip${k?"":" on"}" data-r="${k}">${v}</button>`).join("");
dni.onclick=e=>{const c=e.target.closest("[data-d]");if(!c)return;DZ=c.dataset.d;dni.querySelectorAll(".chip").forEach(b=>b.classList.toggle("on",b===c));rys()};
rynki.onclick=e=>{const c=e.target.closest("[data-r]");if(!c)return;RY=c.dataset.r;rynki.querySelectorAll(".chip").forEach(b=>b.classList.toggle("on",b===c));rys()};
pod.onchange=rys;liga.onchange=rys;
liga.innerHTML+=[...new Set(D.map(x=>x.l))].sort().map(l=>`<option value="${l}">${l}</option>`).join("");
const zl=v=>`<span class="${v>=0?"plus":"minus"}">${v>=0?"+":""}${v.toFixed(0)} zł</span>`;
// value bety to osobna kategoria (niższe szanse, prawdziwe kursy) - nie mieszamy ich ze zwykłymi typami
function rys(){const P=pod.checked?0.88:1;const baza=D.filter(x=>(!DZ||x.d===DZ)&&(!liga.value||x.l===liga.value));
const xs=baza.filter(x=>RY==="value"?x.v0:(!x.v0&&(!RY||x.r===RY)));
opisKat.innerHTML=RY==="value"?"Pokazuję tylko value bety: typy, w których model widział przewagę nad kursem bukmachera. Liczone po prawdziwych kursach.":
`Value bety są liczone osobno (${baza.filter(x=>x.v0).length} rozliczonych) &mdash; zobacz kategorię „Value bety”.`;
const prz=[[0,50],[50,60],[60,70],[70,80],[80,90],[90,101]];let wiersze="",S={n:0,t:0,kn:0,kz:0,sz:0,sp:0};
for(const [a,b] of prz){const g=xs.filter(x=>x.p*100>=a&&x.p*100<b);if(!g.length)continue;
const t=g.filter(x=>x.ok).length,sp=g.reduce((s,x)=>s+x.p,0)/g.length*100;
const zk=g.filter(x=>x.k),kz=zk.reduce((s,x)=>s+(x.ok?100*P*x.k:0)-100,0);
const sz=g.reduce((s,x)=>s+(x.ok?100*P*(1/x.p)*0.93:0)-100,0);
S.n+=g.length;S.t+=t;S.kn+=zk.length;S.kz+=kz;S.sz+=sz;S.sp+=sp*g.length;
wiersze+=`<tr><td><b>${a===0?"poniżej 50":a+"–"+Math.min(b,100)}%</b></td><td>${g.length}</td><td>${t}</td><td>${sp.toFixed(1)}%</td>
<td><b>${(t/g.length*100).toFixed(1)}%</b></td><td>${zk.length?zk.length+" &middot; "+zl(kz):"-"}</td><td>${zl(sz)}</td></tr>`}
const cl=baza.filter(x=>x.k0&&x.k),clv=a=>a.length?a.reduce((s,x)=>s+(x.k0/x.k-1),0)/a.length*100:0,
plus=a=>a.length?a.filter(x=>x.k0>x.k+0.001).length/a.length*100:0,vb=cl.filter(x=>x.v0);
clv.innerHTML=cl.length?`<h3 style="margin:0 0 6px;font-size:16px">Ruch kursów (CLV)</h3>
<p class="m">Porównanie kursu z chwili, gdy typ pierwszy raz pojawił się na stronie, z ostatnim kursem przed meczem. Jeśli kurs potem
spadł, rynek „przyznał rację” modelowi &mdash; to najlepszy wczesny znak, że model ma przewagę (szybszy niż czekanie na wyniki).</p>
<table><tr><th></th><th>Typów</th><th>Kurs spadł</th><th>Średni CLV</th></tr>
<tr><td>Value bety</td><td>${vb.length}</td><td>${plus(vb).toFixed(0)}%</td><td><b class="${clv(vb)>=0?"plus":"minus"}">${clv(vb)>=0?"+":""}${clv(vb).toFixed(1)}%</b></td></tr>
<tr><td>Wszystkie typy z kursem</td><td>${cl.length}</td><td>${plus(cl).toFixed(0)}%</td><td><b class="${clv(cl)>=0?"plus":"minus"}">${clv(cl)>=0?"+":""}${clv(cl).toFixed(1)}%</b></td></tr></table>
<p class="m">CLV dodatni (na plus) przez dłuższy czas = model wyprzedza bukmachera. Ujemny = rynek wie więcej.</p>`:"";
tab.innerHTML=xs.length?`<h3 style="margin:0 0 6px;font-size:16px">Według prawdopodobieństwa</h3><table><tr><th>Prawdopodobieństwo</th><th>Typów</th><th>Weszło</th><th>Model mówił</th><th>Weszło %</th>
<th>Z kursem bukmachera</th><th>Szacunek (wszystkie)</th></tr>${wiersze}
<tr><td><b>RAZEM</b></td><td><b>${S.n}</b></td><td><b>${S.t}</b></td><td>${(S.sp/S.n).toFixed(1)}%</td><td><b>${(S.t/S.n*100).toFixed(1)}%</b></td>
<td>${S.kn?S.kn+" &middot; "+zl(S.kz):"-"}</td><td>${zl(S.sz)}</td></tr></table>
<p class="m">Postawiono łącznie ${S.n*100} zł (100 zł na każde zdarzenie).</p>`:'<p>Brak rozliczonych typów. Typy zapisują się przed meczem, a rozliczają kilka godzin po jego końcu.</p>';
// ---- baza: strategie, bilans dzień po dniu, rynki, ligi ----
const zK=x=>x.k?(x.ok?100*P*x.k:0)-100:0, zS=x=>(x.ok?100*P*(1/x.p)*0.93:0)-100;
const podsum=g=>({n:g.length,t:g.filter(x=>x.ok).length,sp:g.reduce((s,x)=>s+x.p,0)/(g.length||1)*100,
 kn:g.filter(x=>x.k).length,kz:g.reduce((s,x)=>s+zK(x),0),sz:g.reduce((s,x)=>s+zS(x),0)});
const wiersz=(nazwa,q)=>`<tr><td><b>${nazwa}</b></td><td>${q.n}</td><td>${(q.t/(q.n||1)*100).toFixed(1)}%</td><td>${q.sp.toFixed(1)}%</td>
<td>${q.kn?q.kn+" &middot; "+zl(q.kz):"-"}</td><td>${zl(q.sz)}</td><td>${(q.sz/(q.n*100||1)*100).toFixed(1)}%</td></tr>`;
const nag=`<tr><th></th><th>Typów</th><th>Weszło</th><th>Model mówił</th><th>Z kursem bukm.</th><th>Szacunek</th><th>ROI (szac.)</th></tr>`;
const grupuj=f=>{const G={};xs.forEach(x=>{(G[f(x)]=G[f(x)]||[]).push(x)});return Object.entries(G).map(([k,g])=>[k,podsum(g)]).sort((a,b)=>b[1].n-a[1].n)};
if(xs.length){
const ids={};xs.forEach(x=>{if(!ids[x.id]||x.p>ids[x.id].p)ids[x.id]=x});
const S1=Object.values(ids),S2=baza.filter(x=>x.v0&&x.k),S3=xs.filter(x=>x.p>=0.7&&x.p<0.85),S4=xs.filter(x=>x.p>=0.85);
strat.innerHTML=`<h3 style="margin:0 0 6px;font-size:16px">Strategie (100 zł na każde zdarzenie)</h3><div style="overflow-x:auto"><table>${nag}
${wiersz("Najpewniejszy typ każdego meczu",podsum(S1))}${wiersz("Value bety (kurs bukmachera)",podsum(S2))}
${wiersz("Wszystkie typy 70–85%",podsum(S3))}${wiersz("Wszystkie typy 85% i więcej",podsum(S4))}${wiersz(RY==="value"?"Wszystkie value bety":"Wszystkie typy (bez value betów)",podsum(xs))}</table></div>
<p class="m">Szacunek: typy bez kursu bukmachera liczone po kursie uczciwym minus 7% marży. Value bety: prawdziwe kursy.</p>`;
const dni=[...new Set(xs.map(x=>x.d))].sort((a,b)=>ts(a)-ts(b));let cs=0,ck=0;const ps=[],pk=[],rows=[];
dni.forEach(d=>{const q=podsum(xs.filter(x=>x.d===d));cs+=q.sz;ck+=q.kz;ps.push(cs);pk.push(ck);
rows.push(`<tr><td>${d.slice(0,5).replace("/",".")}</td><td>${q.n}</td><td>${(q.t/q.n*100).toFixed(0)}%</td><td>${zl(q.sz)}</td><td>${zl(cs)}</td></tr>`)});
// każda linia ma własną skalę i podpisane kwoty (szacunek jest dużo większy niż wynik po prawdziwych kursach)
const wyk=(a,kol,tyt)=>{const W=600,H=110,lo=Math.min(...a,0),hi=Math.max(...a,0),rg=(hi-lo)||1,y=v=>H-6-(v-lo)/rg*(H-12),kw=v=>(v>0?"+":"")+Math.round(v).toLocaleString("pl")+" zł";
return`<p style="margin:10px 0 2px"><b style="color:${kol}">${tyt}: ${kw(a[a.length-1])}</b> <span class="m">najwyżej ${kw(hi)}, najniżej ${kw(lo)}</span></p>
<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:110px"><line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="#888" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>
<polyline fill="none" stroke="${kol}" stroke-width="2.5" vector-effect="non-scaling-stroke" points="${a.map((v,i)=>`${i/(a.length-1)*W},${y(v)}`).join(" ")}"/></svg>`};
bilans.innerHTML=`<h3 style="margin:0 0 6px;font-size:16px">Bilans dzień po dniu</h3>
${dni.length>1?(xs.some(x=>x.k)?wyk(pk,"#2FA86B","Po prawdziwych kursach"):"")+wyk(ps,"#4a7bd0","Szacunek, wszystkie typy")+'<p class="m">Przerywana linia to zero. Szacunek zakłada kurs uczciwy minus 7% marży.</p>':""}
<div style="overflow-x:auto"><table><tr><th>Dzień</th><th>Typów</th><th>Weszło</th><th>Wynik dnia (szac.)</th><th>Razem (szac.)</th></tr>${rows.reverse().join("")}</table></div>`;
rynkiTab.innerHTML=`<h3 style="margin:0 0 6px;font-size:16px">Według rynku</h3><div style="overflow-x:auto"><table>${nag}${grupuj(x=>RN[x.r]||x.r||"inne").map(([k,q])=>wiersz(k,q)).join("")}</table></div>`;
ligiTab.innerHTML=`<h3 style="margin:0 0 6px;font-size:16px">Według ligi</h3><div style="overflow-x:auto"><table>${nag}${grupuj(x=>x.l).map(([k,q])=>wiersz(k,q)).join("")}</table></div>`;
}else{strat.innerHTML=bilans.innerHTML=rynkiTab.innerHTML=ligiTab.innerHTML=""}
posort=xs.map(x=>[ts(x.d),x]).sort((a,b)=>b[0]-a[0]||b[1].p-a[1].p).map(a=>a[1]);ILE=100;rysListe()}
// lista rysowana po 100 wierszy - przy całej bazie telefon by się zawieszał
let posort,ILE;
function rysListe(){const xs=posort;lista.innerHTML=xs.length?`<h3 style="margin:0 0 6px;font-size:16px">Lista typów (${xs.length})</h3><table><tr><th>Data</th><th>Mecz</th><th>Wynik</th><th>Typ</th><th>Szansa</th><th>Kurs</th><th></th></tr>
${xs.slice(0,ILE).map(x=>`<tr><td>${x.d.slice(0,5)}</td><td>${x.m} <span class="m">${x.l}</span></td><td>${x.w}</td>
<td>${x.t}</td><td>${(x.p*100).toFixed(0)}%</td><td>${x.k?x.k.toFixed(2):"-"}</td><td>${x.ok?"&#x2705;":"&#x274C;"}</td></tr>`).join("")}</table>${xs.length>ILE?`<button class="chip" id="wiecej" style="margin-top:10px">Pokaż kolejne 100 (zostało ${xs.length-ILE})</button>`:""}`:""}
// zwijanie: dotknięcie nagłówka bloku
const ZW=new Set((()=>{try{return JSON.parse(localStorage.getItem("rozlZw")||"[]")}catch(e){return[]}})());
const zwU=()=>document.querySelectorAll(".k[id]").forEach(k=>k.classList.toggle("zwk",ZW.has(k.id)));
document.addEventListener("click",e=>{if(e.target.closest("#wiecej")){ILE+=100;rysListe();return}
const h=e.target.closest(".k[id]>h3");if(!h)return;const k=h.parentElement.id;ZW.has(k)?ZW.delete(k):ZW.add(k);zwU();try{localStorage.setItem("rozlZw",JSON.stringify([...ZW]))}catch(e){}});
rys();zwU();
</script></body></html>"""


# ---------- POWIADOMIENIA NA TELEFON (Web Push) ----------
def vapid_klucze(cache):
    """Para kluczy do powiadomień - tworzona raz i zapamiętywana."""
    k = cache.get("push|vapid")
    if k:
        cache.set("push|vapid", k)            # odświeżamy datę, żeby sprzątanie po 40 dniach go nie usunęło
        return k
    try:
        import base64
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
    except ImportError:
        return None
    priv = ec.generate_private_key(ec.SECP256R1())
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    k = {"pub": base64.urlsafe_b64encode(pub).rstrip(b"=").decode(), "priv": pem}
    cache.set("push|vapid", k)
    return k


def raport_powiadomienie(mecze_html, historia, url):
    dzis = datetime.now().strftime("%d/%m/%Y")
    wczoraj = (datetime.now() - timedelta(days=1)).strftime("%d/%m/%Y")
    dzisiejsze = [m for m in mecze_html if m["data"] == dzis]
    pewne = []
    for m in dzisiejsze:
        kand = [x for x in m["typy"] if x.get("kat") != "zaw" and 65 <= x["p"] <= 90]
        if kand:
            x = max(kand, key=lambda x: x["p"])
            pewne.append((x["p"], m, x))
    pewne.sort(key=lambda z: -z[0])
    value = sum(1 for m in dzisiejsze for x in m["typy"]
                if x.get("value") and x.get("rynek") and x["p"] / 100 * x["rynek"] - 1 <= 0.4)
    linie = [f"{m['godz']} {m['h']}–{m['g']}: {x['typ']} ({p:.0f}%)" for p, m, x in pewne[:3]]
    if value:
        linie.append(f"💎 Value betów dziś: {value}")
    roz = [tp for e in historia.values() if e["data"] == wczoraj and "wynik" in e
           for tp in e["typy"] if tp.get("traf") is not None]
    if roz:
        tr = sum(1 for tp in roz if tp["traf"])
        linie.append(f"🧾 Wczoraj weszło {tr}/{len(roz)} typów")
    if not linie:
        linie = ["Dziś brak typów spełniających kryteria."]
    return {"title": f"⚽ Prognozy na {dzis[:5].replace('/', '.')} (meczów: {len(dzisiejsze)})",
            "body": "\n".join(linie), "url": url or "./index.html"}


def wyslij_powiadomienia(cache, dane):
    """Wysyła powiadomienie na każde urządzenie zapisane w sekrecie PUSH_SUB."""
    surowe = (os.environ.get("PUSH_SUB") or "").strip()
    if not surowe:
        return False
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        print("Powiadomienia: brak biblioteki pywebpush (pip install pywebpush)")
        return False
    k = vapid_klucze(cache)
    if not k:
        return False
    import tempfile
    try:
        subs = json.loads(surowe)
    except ValueError:
        subs = [json.loads(x) for x in surowe.splitlines() if x.strip().startswith("{")]
    if isinstance(subs, dict):
        subs = [subs]
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(k["priv"])
        plik = f.name
    ok = 0
    for sub in subs:
        try:
            webpush(subscription_info=sub, data=json.dumps(dane, ensure_ascii=False),
                    vapid_private_key=plik, vapid_claims={"sub": "mailto:prognozy@example.com"})
            ok += 1
        except Exception as e:
            print(f"Powiadomienia: nie wysłano ({e}). Jeśli to się powtarza, włącz powiadomienia na stronie "
                  f"jeszcze raz i podmień sekret PUSH_SUB.")
    os.remove(plik)
    print(f"Powiadomienia: wysłano na {ok}/{len(subs)} urządzeń")
    return ok > 0


# ---------- APLIKACJA NA TELEFON (PWA) ----------
PWA_HEAD = """<link rel="manifest" href="manifest.webmanifest"><meta name="theme-color" content="#15243A">
<link rel="icon" href="ikona2-192.png"><link rel="apple-touch-icon" sizes="180x180" href="ikona2-180.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Prognozy"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">"""


def zapisz_pwa(katalog):
    import base64
    with open(os.path.join(katalog, "manifest.webmanifest"), "w", encoding="utf-8") as f:
        json.dump({"name": "Prognozy piłkarskie", "short_name": "Prognozy", "start_url": "./index.html",
                   "scope": "./", "display": "standalone", "background_color": "#0E1A2B", "theme_color": "#15243A",
                   "icons": [{"src": "ikona2-192.png", "sizes": "192x192", "type": "image/png"},
                             {"src": "ikona2-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]},
                  f, ensure_ascii=False)
    for n, b in ((180, IKONA_180), (192, IKONA_192), (512, IKONA_512)):
        with open(os.path.join(katalog, f"ikona2-{n}.png"), "wb") as f:
            f.write(base64.b64decode(b))
    with open(os.path.join(katalog, "sw.js"), "w", encoding="utf-8") as f:
        f.write("self.addEventListener('install',e=>self.skipWaiting());"
                "self.addEventListener('activate',e=>self.clients.claim());"
                "self.addEventListener('fetch',e=>{e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)))});"
                "self.addEventListener('push',e=>{let d={};try{d=e.data.json()}catch(x){d={title:'Prognozy',body:e.data?e.data.text():''}}"
                "e.waitUntil(self.registration.showNotification(d.title||'Prognozy',{body:d.body||'',icon:'ikona2-192.png',"
                "badge:'ikona2-192.png',data:{url:d.url||'./index.html'}}))});"
                "self.addEventListener('notificationclick',e=>{e.notification.close();"
                "e.waitUntil(clients.openWindow(e.notification.data&&e.notification.data.url||'./index.html'))});")


IKONA_192 = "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"
IKONA_180 = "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"
IKONA_512 = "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"


# ---------- strona HTML ----------
STRONA = """<!DOCTYPE html>
<html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Prognozy __DATA__</title>
__PWA__
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@500;600;700&family=Barlow:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{--bg:#f4f6f9;--card:#fff;--txt:#1d2330;--mut:#6b7385;--lin:#e3e7ee}
@media(prefers-color-scheme:dark){:root{--bg:#12151b;--card:#1b2029;--txt:#e8ebf1;--mut:#97a0b3;--lin:#2b313d}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,Segoe UI,Arial;background:var(--bg);color:var(--txt)}
header{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--lin);padding:12px 16px}
h1{font-size:18px;margin:0 0 8px}.filtry{display:flex;flex-wrap:wrap;gap:12px;align-items:center;color:var(--mut);font-size:13px}
.filtry select{padding:5px 8px;border:1px solid var(--lin);border-radius:8px;background:var(--bg);color:var(--txt)}
.filtry input[type=search]{padding:6px 10px;border:1px solid var(--lin);border-radius:8px;background:var(--bg);color:var(--txt);min-width:180px}
main{max-width:1000px;margin:0 auto;padding:16px}
.mecz{background:var(--card);border:1px solid var(--lin);border-radius:12px;margin-bottom:16px;overflow:hidden}
.top{padding:12px 16px;border-bottom:1px solid var(--lin)}.top b{font-size:16px}.top .m{color:var(--mut);font-size:12px}
.info{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:6px;font-size:12px;color:var(--mut)}
table{width:100%;border-collapse:collapse}th,td{padding:7px 10px;text-align:left;border-bottom:1px solid var(--lin);white-space:nowrap}
th{font-size:11px;text-transform:uppercase;color:var(--mut);font-weight:600}
.wrap{overflow-x:auto}.p{display:inline-block;min-width:54px;text-align:center;padding:2px 8px;border-radius:999px;font-weight:700}
.z1{background:#00b050;color:#fff}.z2{background:#92d050;color:#000}.z3{background:#ffeb84;color:#000}.z4{background:#f8cbad;color:#000}
.st{display:inline-flex;align-items:center;gap:6px}.bar{width:46px;height:6px;border-radius:3px;background:var(--lin);overflow:hidden}
.bar i{display:block;height:100%}.val{background:#ffd700;color:#000;font-weight:700;padding:1px 6px;border-radius:6px;font-size:11px}
.leg{font-size:12px;color:var(--mut);margin:0 0 12px}.ukryj{display:none}
@media(max-width:640px){.leg{display:none}}
.c-br{display:none}.top{cursor:pointer;position:relative;padding-right:34px!important}
.strz{position:absolute;right:14px;top:12px;font-size:16px;color:var(--mut)}
.skrot{display:none;margin-top:6px;font-size:13px}.mecz.zw .skrot{display:block}.mecz.zw .wrap,.mecz.zw .info{display:none}
.zwbar{display:flex;gap:6px;margin:0 0 10px}.fsum{cursor:pointer;font-weight:600;font-size:13px;color:var(--mut);margin-bottom:6px;list-style:none}
.fsum::-webkit-details-marker{display:none}
header.schowany{transform:translateY(-102%)}.zbz>:not(.zbh){display:none!important}
.zbb{display:inline-flex;align-items:center;gap:10px;background:none;border:0;padding:4px 0;margin:0;color:var(--txt);font:inherit;font-family:var(--cond);font-weight:700;cursor:pointer;text-align:left}
.zbb i{font-style:normal;font-size:14px;color:var(--mut);transition:transform .2s;padding:0 4px}.zbb[aria-expanded="false"] i{transform:rotate(-90deg)}
.zbh>.zbb{font-size:18px}.tdtop .zbb{padding:4px 2px}.top3.zbz .seg{display:none!important}.top3.zbz{padding-bottom:8px}
body:has(#moje:not(.panel-ukryty)) #kbtn{display:none}#mkTxt{width:100%;font:15px/1.45 Barlow,system-ui,sans-serif;padding:10px 12px;border-radius:10px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);resize:vertical}
.mkbtn{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}.mkbtn .kbt{cursor:pointer}.nowe .np{color:var(--win)}.nowe .nm{color:var(--loss)}
.mksum{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:10px}.mksum small,.mkkw small{display:block;color:var(--mut);font-size:12px}.mksum b{font:700 26px/1.2 var(--cond)}
.mkwyk{width:100%;height:100px;margin-bottom:12px}.mkk.wyg{border-color:var(--win)}.mkk.prz{border-color:var(--loss)}
.mkkw{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.mkkw b{font:700 20px var(--cond)}
.mkl{display:grid;grid-template-columns:24px 1fr auto;gap:8px;align-items:center;padding:8px 0;border-top:1px solid var(--lin)}.mkl b{font:600 16px/1.2 var(--cond)}.mkl small{display:block;color:var(--mut)}.mkw{font:700 14px var(--cond);background:var(--bg);border-radius:6px;padding:1px 7px}
.mkr{display:flex;gap:4px}.mkr button{width:32px;height:32px;border-radius:8px;border:1px solid var(--lin);background:var(--bg);color:var(--mut);cursor:pointer;font-size:14px}.mkr button.on{background:var(--amber);color:var(--amber-t);border-color:var(--amber)}
.mkstopka button{background:none;border:0;color:var(--mut);cursor:pointer;padding:4px 0;font:inherit;font-size:13px}
.mke{border:1px solid var(--lin);border-radius:12px;padding:10px;margin-bottom:10px}.mke input,.mkform input:not([type=checkbox]){font:16px Barlow,system-ui,sans-serif;padding:7px 10px;border-radius:8px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);min-width:0}
.mke-m,.mke-t{display:flex;gap:6px;align-items:center;margin-bottom:6px}.mke-m input,.mke-t input{flex:1;width:0}.mke-t input.kr{flex:0 0 72px;text-align:center}.mke-m button{background:none;border:0;color:var(--mut);font-size:22px;cursor:pointer;width:32px;height:32px}
.mkform{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:center;margin:12px 0}.mkform input:not([type=checkbox]){width:96px}
.ostrz{margin:8px 0;padding:8px 10px;border-radius:8px;font-size:13px;line-height:1.4;background:color-mix(in srgb,var(--amber) 14%,transparent);color:var(--txt)}.ostrz.moc{background:color-mix(in srgb,var(--loss) 20%,transparent)}#ksum .ostrz{grid-column:1/-1;font-weight:400}
.uw{color:var(--amber);font-size:12px}.mecz.zw .kont{display:none}.mecz .kont{margin:10px 16px}.kont{margin:10px 0;padding:10px 12px;border:1px solid var(--lin);border-radius:10px;display:flex;flex-wrap:wrap;gap:6px 28px}.kont>b{flex:1 0 100%}.kont>div{flex:1 1 220px}.kont span{color:var(--mut);font-size:12px}.kont p{margin:3px 0}.kont p.out{font-weight:600}.kont small{display:block;color:var(--mut);font-weight:400}
.ftog{display:flex;align-items:center;gap:10px;width:100%;background:none;border:0;padding:4px 0 8px;color:var(--txt);cursor:pointer;text-align:left;font:600 15px var(--cond)}
.ftog span{white-space:nowrap}.ftog small{flex:1;min-width:0;color:var(--mut);font:500 12px Barlow,system-ui,sans-serif;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ftog i{font-style:normal;color:var(--mut);transition:transform .25s}.ftog[aria-expanded="false"] i{transform:rotate(-90deg)}
.fbox{display:grid;grid-template-rows:1fr;transition:grid-template-rows .3s ease}.fbox.zw{grid-template-rows:0fr}
.fin{overflow:hidden;min-height:0}.fbox.zw .fin{height:0;visibility:hidden}
@media(max-width:640px){
header{position:static;padding:10px 12px}h1{font-size:16px;line-height:1.4}
.filtry{gap:8px}.filtry label{flex:1 1 100%}.filtry input[type=range]{width:55%}.filtry select,.filtry input[type=search]{flex:1;min-width:0;max-width:100%}
.chipy{flex-wrap:nowrap!important;overflow-x:auto;-webkit-overflow-scrolling:touch;padding-bottom:4px;scrollbar-width:none}
.chipy::-webkit-scrollbar{display:none}.chip{flex:0 0 auto;padding:6px 12px}
main{padding:10px 8px}.top{padding:10px 12px}.top b{font-size:15px}
.wrap{overflow:visible}.wrap table,.wrap tbody{display:block;width:100%}
.wrap tr:has(th){display:none}
.wrap tr{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;padding:10px 12px;border-bottom:1px solid var(--lin)}
.wrap td{border:0;padding:0;white-space:normal}
.c-typ{flex:1 1 0;min-width:0;font-weight:600;font-size:14px}.c-m{flex:1 1 100%;order:-1;font-size:13px}
.c-br{display:block;flex-basis:100%;height:0}
.c-x{font-size:12px;color:var(--mut)}.c-x::before{content:attr(data-l) ": ";color:var(--mut)}
.c-x .st{color:var(--txt)}.bar{width:32px}
#gen,#vb{padding:0 12px}.gprop{grid-template-columns:1fr}
#kpanel{right:8px;left:8px;width:auto;max-width:none;bottom:70px;max-height:70vh}
#kbtn{right:12px;bottom:12px}
}
.chipy{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.chip{padding:6px 14px;border-radius:999px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);font-weight:600;font-size:13px;cursor:pointer}
.chip.on{background:#305496;border-color:#305496;color:#fff}
.dod{width:28px;height:28px;border-radius:8px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);font-weight:700;cursor:pointer}
.dod.on{background:#305496;color:#fff;border-color:#305496}
#kbtn{position:fixed;right:16px;bottom:16px;z-index:20;padding:12px 18px;border:0;border-radius:999px;background:#305496;color:#fff;font-weight:700;box-shadow:0 4px 14px rgba(0,0,0,.25);cursor:pointer}
#kpanel{position:fixed;right:16px;bottom:72px;z-index:20;width:380px;max-width:calc(100vw - 32px);max-height:75vh;overflow:auto;background:var(--card);border:1px solid var(--lin);border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.25);padding:14px;display:none}
#kpanel.otw{display:block}#kpanel h2{font-size:16px;margin:0 0 8px}
.kp{border-bottom:1px solid var(--lin);padding:8px 0;font-size:13px}.kp .mm{color:var(--mut);font-size:11px}
.kp input,.kform input{width:70px;padding:4px 6px;border:1px solid var(--lin);border-radius:6px;background:var(--bg);color:var(--txt)}
.kp .x{float:right;border:0;background:none;color:var(--mut);font-size:16px;cursor:pointer}
.ksum{display:grid;grid-template-columns:1fr auto;gap:4px 12px;font-size:13px;margin-top:10px}.ksum b{text-align:right}
.kform input[type=checkbox]{width:auto}.kform{display:flex;flex-wrap:wrap;gap:8px;font-size:12px;color:var(--mut);margin:8px 0;align-items:center}
.kbt{padding:7px 12px;border:0;border-radius:8px;background:#305496;color:#fff;font-weight:600;cursor:pointer;margin:4px 4px 0 0}
.kbt.sz{background:var(--lin);color:var(--txt)}
#gen{background:var(--card);border:1px solid var(--lin);border-radius:12px;margin-bottom:16px;padding:0 16px}
#gen summary{padding:14px 0;font-weight:700;font-size:15px;cursor:pointer}
.gprop{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;padding-bottom:16px}
.gk{border:1px solid var(--lin);border-radius:10px;padding:10px 12px;font-size:13px}
.gk h3{margin:0 0 6px;font-size:14px;display:flex;justify-content:space-between}
.gk ul{margin:6px 0;padding-left:18px}.mm{color:var(--mut);font-size:11px}
#vb{background:var(--card);border:1px solid var(--lin);border-radius:12px;margin-bottom:16px;padding:0 16px}
#vb summary{padding:14px 0;font-weight:700;font-size:15px;cursor:pointer}.plus{color:#00b050;font-weight:700}.gk li{margin:3px 0}.gk .mm{color:var(--mut);font-size:11px}.knot{font-size:11px;color:var(--mut);margin-top:8px}

/* ===== Nocny stadion: granat, kreda, światło reflektorów ===== */
:root{--bg:#EEF2F6;--card:#FFFFFF;--txt:#12233A;--mut:#5B6B80;--lin:#D6DEE8;--amber:#C98A12;--amber-t:#fff;
--win:#1F9A5E;--loss:#D2492F;--home:#3F7FC4;--away:#C98A12;--cond:"Barlow Condensed","Arial Narrow",sans-serif}
@media(prefers-color-scheme:dark){:root{--bg:#0E1A2B;--card:#15243A;--txt:#E9EEF5;--mut:#8FA3BC;--lin:#23364F;
--amber:#F2B33D;--amber-t:#1B1405;--win:#2FA86B;--loss:#E05A47;--home:#7FB3E8;--away:#F2B33D}}
body{font:15px/1.5 Barlow,system-ui,sans-serif;background:var(--bg)}
a{color:var(--amber)}:focus-visible{outline:2px solid var(--amber);outline-offset:2px}
header{background:var(--card);padding:0 16px 10px;border-bottom:1px solid var(--lin)}
.bar1{display:flex;align-items:center;gap:10px;padding:12px 0 8px}
.bar1 img{width:30px;height:30px;border-radius:7px}
.brand{font-family:var(--cond);font-weight:700;font-size:24px;letter-spacing:.2px;line-height:1}
.czas{color:var(--mut);font-size:13px;margin-left:auto;text-align:right}
.taby{display:flex;gap:4px;overflow-x:auto;scrollbar-width:none;border-bottom:1px solid var(--lin);margin:0 -16px 10px;padding:0 12px}
.taby::-webkit-scrollbar{display:none}
.tab{flex:0 0 auto;font-family:var(--cond);font-weight:600;font-size:17px;padding:8px 12px;border:0;background:none;color:var(--mut);
border-bottom:3px solid transparent;cursor:pointer;text-decoration:none}
.tab.on{color:var(--txt);border-bottom-color:var(--amber)}
.kpi{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:var(--mut);margin:2px 0 10px}
.kpi b{font-family:var(--cond);font-size:19px;color:var(--txt);font-weight:700;margin-right:3px}
.chip{background:var(--card);border-color:var(--lin);font-family:var(--cond);font-size:15px;font-weight:600}
.chip.on{background:var(--amber);border-color:var(--amber);color:var(--amber-t)}
#kbtn{background:var(--amber);color:var(--amber-t);font-family:var(--cond);font-size:17px}
.kbt{background:var(--amber);color:var(--amber-t)}.kbt.sz{background:var(--lin);color:var(--txt)}
.mecz{border-radius:14px;border-color:var(--lin);box-shadow:none}
.top{padding:12px 16px 14px;border-bottom:1px solid var(--lin)}
.meta{display:flex;gap:8px;align-items:center;font-size:13px;color:var(--mut)}
.liga{font-weight:600;color:var(--txt)}.godz{font-family:var(--cond);font-weight:600;font-size:16px;color:var(--txt);
background:var(--bg);border-radius:6px;padding:0 7px}
.sb{display:grid;grid-template-columns:1fr minmax(150px,240px) 1fr;align-items:center;gap:12px;margin-top:8px}
.sb .t{font-family:var(--cond);font-weight:700;font-size:24px;line-height:1.1}.sb .t2{text-align:right}
.xg{display:grid;grid-template-columns:auto 1fr auto;gap:8px;align-items:center;font-family:var(--cond);font-weight:700;font-size:18px}
.xgbar{height:8px;border-radius:4px;background:var(--away);overflow:hidden}.xgbar i{display:block;height:100%;background:var(--home)}
.xg .h{color:var(--home)}.xg .a{color:var(--away)}
.wdl{margin-top:10px}.wdlbar{display:flex;height:6px;border-radius:3px;overflow:hidden;gap:2px}
.wdlbar i{display:block;height:100%}.w1{background:var(--home)}.wx{background:var(--mut)}.w2{background:var(--away)}
.wdlt{display:flex;justify-content:space-between;gap:8px;margin-top:4px;font-size:13px;color:var(--mut)}
.wdlt b{font-family:var(--cond);font-size:18px;color:var(--txt);margin-right:3px}.wdlt b.h{color:var(--home)}.wdlt b.a{color:var(--away)}
.wdlt span:nth-child(2){text-align:center}.wdlt span:last-child{text-align:right}
@media(max-width:640px){.wdlt span{font-size:11px}.wdlt b{display:block;font-size:17px}}.xgl{grid-column:1/-1;text-align:center;font:500 11px Barlow,sans-serif;color:var(--mut);margin-top:-4px}
.info{gap:6px 8px;margin-top:10px}.info span{background:var(--bg);border-radius:6px;padding:2px 8px}
.p{font-family:var(--cond);font-size:16px;border-radius:7px;padding:1px 8px}
.z1{background:var(--win);color:#fff}.z2{background:#7CC36B;color:#10230f}.z3{background:#F2B33D;color:#2a1c00}.z4{background:#E58A5C;color:#2b1205}
th{text-transform:none;font-size:12px;letter-spacing:0}
.dod{border-radius:8px}.dod.on{background:var(--amber);border-color:var(--amber);color:var(--amber-t)}
.val{background:var(--amber);color:var(--amber-t)}
.panel-ukryty{display:none!important}
.nowe{padding:4px 0 24px}.tdhead h2{font:700 26px var(--cond);margin:8px 0 4px}.tdhead p{margin:0 0 12px}
.tdseg button small{opacity:.7;margin-left:4px}
.tdlista{align-items:start;display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}
.tdk{background:var(--card);border:1px solid var(--lin);border-radius:16px;padding:16px 18px;display:flex;flex-direction:column;gap:10px}
.tdtop{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--mut)}.tdliga{font-weight:600}.tdczas{margin-left:auto;font:600 13px var(--cond);color:var(--txt);background:var(--bg);border:1px solid var(--lin);border-radius:999px;padding:2px 10px}
.tdn{display:grid;place-items:center;width:26px;height:26px;border-radius:50%;background:var(--amber);color:#0E1A2B;font:700 14px var(--cond)}
.tdmecz{font:700 24px/1.15 var(--cond)}.tdmecz span{color:var(--mut);font-weight:400;margin:0 2px}
.tdtyp{display:flex;justify-content:space-between;align-items:stretch;gap:12px;background:var(--bg);border:1px solid var(--lin);border-left:4px solid var(--amber);border-radius:12px;padding:10px 12px}
.tdtyp-l{display:flex;flex-direction:column;justify-content:center;gap:2px}.tdtyp-l small{color:var(--mut);font-size:11px;letter-spacing:.04em}.tdtyp-l>b{font:700 19px/1.2 var(--cond)}
.tdocz{font-size:13px;color:var(--mut)}.tdocz b{color:var(--txt)}
.tdp{display:flex;flex-direction:column;justify-content:center;align-items:center;min-width:92px;border-radius:10px;padding:6px 10px;background:rgba(242,179,61,.18)}
.tdp b{font:700 28px/1 var(--cond)}.tdp small{font-size:11px;color:var(--mut);text-align:center;margin-top:3px}
.tdp.hi{background:#2FA86B;color:#fff}.tdp.hi small{color:rgba(255,255,255,.85)}.tdp.mid{background:rgba(47,168,107,.22)}
.tdst{width:100%;border-collapse:collapse;font-size:14px}.tdst th{font:600 11px var(--sans,system-ui);color:var(--mut);text-align:right;padding:0 6px 6px}.tdst th:first-child{text-align:left}
.tdst td{padding:8px 6px;border-top:1px solid var(--lin);text-align:right;font:600 17px var(--cond)}.tdst td:first-child{text-align:left;font:600 15px var(--sans,system-ui)}
.tdst td:first-child small{display:block;font-size:11px;font-weight:400;color:var(--mut)}.tdst tr.gl td:first-child{color:var(--amber)}
.tdpill{position:relative;display:inline-flex;align-items:center;justify-content:flex-end;width:84px;height:24px;border-radius:999px;background:rgba(127,127,127,.18);overflow:hidden}
.tdpill i{position:absolute;left:0;top:0;bottom:0;border-radius:999px}.tdpill b{position:relative;padding-right:9px;font:700 14px var(--cond)}
.tdpill.hi i{background:rgba(47,168,107,.75)}.tdpill.mid i{background:rgba(242,179,61,.55)}.tdpill.lo i{background:rgba(224,90,71,.45)}
.tdfoot{margin:0;font-size:12px;color:var(--mut)}
.anbox{background:var(--card);border:1px solid var(--lin);border-radius:14px;padding:12px 14px;margin-bottom:14px}
.anlab{font:700 12px var(--cond);letter-spacing:.04em;color:var(--mut);margin:8px 0 6px}
.anmecze{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px;margin-bottom:6px}
.anm{flex:0 0 auto;text-align:left;background:var(--bg);border:1px solid var(--lin);border-radius:10px;padding:8px 10px;color:var(--txt);cursor:pointer;min-width:128px}
.anm small{display:block;color:var(--mut);font-size:11px}.anm b{display:block;font:600 14px var(--cond)}.anm.on{border-color:var(--amber);box-shadow:0 0 0 1px var(--amber)}
.anrow{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:4px 0}
.antyt{font:700 22px var(--cond);margin:16px 0 10px}
.angrid{display:grid;grid-template-columns:1fr 280px 1fr;gap:12px;align-items:start}
@media(max-width:900px){.angrid{grid-template-columns:1fr}.anmid{order:-1}}
.ank{background:var(--card);border:1px solid var(--lin);border-radius:14px;padding:14px}
.ank-h b{font:700 18px var(--cond)}.ank-big b{font:700 44px var(--cond)}.ank-big span{font:600 20px var(--cond);color:var(--mut);margin-left:4px}
.ank-pas{height:8px;border-radius:99px;background:rgba(127,127,127,.2);overflow:hidden;margin-top:8px}.ank-pas i{display:block;height:100%;background:#2FA86B}
.ank-sr{display:flex;justify-content:space-between;font-size:12px;margin:4px 0 10px}
.ank-wyk{position:relative;display:flex;align-items:flex-end;gap:4px;height:150px;padding-bottom:18px;margin-bottom:8px}
.ank-sl{flex:1;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center}
.ank-sl i{display:block;width:100%;max-height:82%;border-radius:4px 4px 0 0;background:rgba(127,127,127,.35)}.ank-sl i.t{background:#2FA86B}
.ank-sl small{position:absolute;bottom:0;font-size:10px;color:var(--mut)}
.ank-sl{position:relative}.ank-sl small{position:static;margin-top:3px}
.ank-lin{position:absolute;left:0;right:0;border-top:2px dashed var(--txt);opacity:.7}.ank-lin span{position:absolute;right:0;top:-20px;font:700 11px var(--cond);background:var(--txt);color:var(--card);padding:1px 5px;border-radius:4px}
.ank-tab{width:100%;border-collapse:collapse;font-size:13px}.ank-tab th{font-size:11px;color:var(--mut);text-align:left;padding:4px}.ank-tab td{padding:5px 4px;border-top:1px solid var(--lin)}
.ank-tab .dk{color:var(--mut)}.ank-tab .dk.t{color:#2FA86B}
.anmid{background:#1f7a4d;color:#fff;border-radius:14px;padding:18px 16px;text-align:center}.anmid small{opacity:.85;font:700 12px var(--cond);letter-spacing:.05em}
.ankolo{--p:50;width:150px;height:150px;border-radius:50%;margin:12px auto;display:grid;place-content:center;background:radial-gradient(closest-side,#1f7a4d 78%,transparent 80% 100%),conic-gradient(#9BE15D calc(var(--p)*1%),rgba(255,255,255,.18) 0)}
.ankolo b{font:700 40px var(--cond)}.ankolo span{font-size:12px;opacity:.85}
.anmid p{margin:6px 0}.anmid .m{color:rgba(255,255,255,.8)}
.anmid-st{display:grid;grid-template-columns:1fr 1fr;border-top:1px solid rgba(255,255,255,.2);margin-top:10px;padding-top:10px}.anmid-st b{display:block;font:700 24px var(--cond)}.anmid-st small{font:400 11px var(--sans,system-ui)}
.anocena{display:inline-block;margin-top:10px;background:rgba(255,255,255,.15);border-radius:6px;padding:4px 10px;font:700 12px var(--cond)}
.spgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin:12px 0 6px}
.spbox{background:var(--card);border:1px solid var(--lin);border-radius:14px;padding:12px 14px;border-top:3px solid var(--k,#2FA86B)}.spbox.g{--k:#2FA86B}.spbox.b{--k:#7FB3E8}.spbox.r{--k:#E05A47}
.spbox-t{font:700 15px var(--cond);margin-bottom:6px}
.spr{display:grid;grid-template-columns:minmax(90px,1fr) 1fr 56px 36px;align-items:center;gap:8px;padding:5px 0;font-size:14px}
.spr-n{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.spr-b{height:8px;border-radius:99px;background:rgba(127,127,127,.2);overflow:hidden}.spr-b i{display:block;height:100%;background:var(--k)}
.spr b{font:700 16px var(--cond);text-align:right}.spr small{color:var(--mut);font-size:11px;text-align:right}
.spwrap{overflow-x:auto;background:var(--card);border:1px solid var(--lin);border-radius:14px}
.sptab{width:100%;border-collapse:collapse;font-size:14px;min-width:620px}
.sptab th{font:600 11px var(--sans,system-ui);color:var(--mut);text-align:right;padding:10px 10px 8px;border-bottom:1px solid var(--lin);position:sticky;top:0;background:var(--card)}
.sptab th:first-child,.sptab td:first-child{text-align:left}
.sptab td{padding:7px 10px;text-align:right;border-bottom:1px solid var(--lin);font:500 15px var(--cond)}.sptab td:first-child{font:600 14px var(--sans,system-ui);white-space:nowrap}
.sptab tr:last-child td{border-bottom:0}.spm{display:inline-block;width:22px;color:var(--mut);font-weight:500}
.sptab tr.spt td:first-child{box-shadow:inset 3px 0 0 #7FB3E8}.sptab tr.spz td:first-child{box-shadow:inset 3px 0 0 #E05A47}.sptab tr.spz{background:rgba(224,90,71,.07)}
.sptab td.pc span{display:inline-block;min-width:58px;padding:2px 6px;border-radius:6px;background:linear-gradient(90deg,var(--k) var(--w),transparent var(--w));}
.sptab td.pc.g{--k:rgba(47,168,107,.45)}.sptab td.pc.b{--k:rgba(127,179,232,.4)}.sptab td.pc.r{--k:rgba(224,90,71,.45)}.sptab td.pc0{color:var(--mut)}
.zsub{margin:4px 0 12px}
.nauh{font:700 20px var(--cond);margin:18px 0 4px}.naud{margin:10px 0}.nautab{width:100%;border-collapse:collapse;font-size:14px;margin-top:6px}
.nautab th{font-size:11px;color:var(--mut);text-align:left;padding:4px 6px}.nautab td{padding:6px;border-top:1px solid var(--lin)}
.nautab td.nm{color:#E05A47;font-weight:700}.nautab td.np{color:#2FA86B;font-weight:700}
/* ===== Styl: światło reflektorów nad granatowym boiskiem ===== */
header{background:radial-gradient(900px 180px at 8% -70px,rgba(242,179,61,.16),transparent 70%),
radial-gradient(800px 200px at 92% -90px,rgba(127,179,232,.14),transparent 70%),var(--card)}
@media(prefers-color-scheme:dark){body{background:radial-gradient(1200px 600px at 50% -200px,rgba(127,179,232,.07),transparent 70%),var(--bg);background-attachment:fixed}}
.brand{background:linear-gradient(90deg,var(--txt),var(--amber));-webkit-background-clip:text;background-clip:text;color:transparent}
.tab{transition:color .2s,border-color .25s}
.chip,.seg button,.labbtn,.kbt,.anm,.dod,#kbtn{transition:background-color .18s,border-color .18s,color .18s,transform .12s,box-shadow .18s}
.chip:active,.seg button:active,.labbtn:active,.kbt:active,.anm:active,.dod:active,#kbtn:active{transform:scale(.96)}
.mecz,.tdk,.ank,.spbox,.top3,.anbox{transition:border-color .2s,box-shadow .25s,transform .25s}
@media(hover:hover){.mecz:hover,.tdk:hover,.ank:hover,.spbox:hover{border-color:color-mix(in srgb,var(--amber) 45%,var(--lin));box-shadow:0 10px 28px -14px rgba(0,0,0,.45)}
.tdk:hover,.spbox:hover{transform:translateY(-2px)}.chip:hover,.seg button:hover{border-color:var(--amber)}}
.p.z1{box-shadow:0 0 0 0 rgba(47,168,107,.0)}
#kbtn{box-shadow:0 8px 24px -8px rgba(242,179,61,.6)}
@property --p{syntax:"<number>";inherits:false;initial-value:0}
/* ===== Animacje (wyłączone, gdy system prosi o ograniczenie ruchu) ===== */
@media(prefers-reduced-motion:no-preference){
@keyframes wejscie{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
@keyframes zjazd{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes rosnij{from{transform:scaleX(0)}to{transform:scaleX(1)}}
@keyframes rosnijY{from{transform:scaleY(0)}to{transform:scaleY(1)}}
@keyframes pojaw{from{opacity:0;transform:scale(.6)}to{opacity:1;transform:none}}
@keyframes kolo{from{--p:0}}
@keyframes puls{0%{transform:scale(1)}35%{transform:scale(1.14)}70%{transform:scale(.97)}100%{transform:scale(1)}}
@keyframes blask{0%{box-shadow:0 0 0 0 rgba(47,168,107,.55)}100%{box-shadow:0 0 0 12px rgba(47,168,107,0)}}
header .bar1,header .taby,header .kpi{animation:zjazd .5s cubic-bezier(.2,.8,.2,1) both}
header .taby{animation-delay:.06s}header .kpi{animation-delay:.12s}
.wdlbar i,.xgbar i,.bar i,.tdpill i,.ank-pas i,.spr-b i,.top3 .ser-k i{transform-origin:left center;animation:rosnij .8s cubic-bezier(.2,.8,.2,1) both}
.wdlbar i.wx{animation-delay:.08s}.wdlbar i.w2{animation-delay:.16s}
.ank-sl i{transform-origin:bottom;animation:rosnijY .7s cubic-bezier(.2,.8,.2,1) both}
.ank-sl:nth-child(odd) i{animation-delay:.05s}
.ankolo{animation:kolo 1.1s cubic-bezier(.2,.8,.2,1) both}
.nowe:not(.panel-ukryty){animation:zanik .25s ease both}@keyframes zanik{from{opacity:0}to{opacity:1}}
.tdk{animation:wejscie .5s cubic-bezier(.2,.8,.2,1) both}
.tdk:nth-child(2){animation-delay:.07s}.tdk:nth-child(3){animation-delay:.14s}.tdk:nth-child(4){animation-delay:.21s}.tdk:nth-child(5){animation-delay:.28s}
.tdp.hi{animation:pojaw .45s .25s cubic-bezier(.3,1.5,.5,1) both,blask 1.2s .7s ease-out}
.ser-k i{animation:pojaw .3s cubic-bezier(.3,1.4,.5,1) both}
.ser-k i:nth-child(2){animation-delay:.03s}.ser-k i:nth-child(3){animation-delay:.06s}.ser-k i:nth-child(4){animation-delay:.09s}
.ser-k i:nth-child(5){animation-delay:.12s}.ser-k i:nth-child(6){animation-delay:.15s}.ser-k i:nth-child(7){animation-delay:.18s}
.ser-k i:nth-child(8){animation-delay:.21s}.ser-k i:nth-child(9){animation-delay:.24s}.ser-k i:nth-child(10){animation-delay:.27s}
.top3 .ser-k i{animation:pojaw .3s cubic-bezier(.3,1.4,.5,1) both}
.mecz:not(.zw) .wrap,.mecz:not(.zw) .info{animation:zjazd .3s ease both}
.lab:not(.panel-ukryty){animation:zjazd .3s ease both}
#kbtn.puls{animation:puls .5s ease}
.tdhead,.antyt{animation:wejscie .4s cubic-bezier(.2,.8,.2,1) both}
@keyframes spada{0%{opacity:0;transform:translateY(-22px) rotate(-14deg)}60%{opacity:1;transform:translateY(3px) rotate(4deg)}100%{opacity:1;transform:none}}
@keyframes odslon{from{clip-path:inset(0 100% 0 0)}to{clip-path:inset(0 0 0 0)}}
@keyframes przewin{from{opacity:0;transform:translateY(-9px)}to{opacity:1;transform:none}}
.ser-k i,.top3 .ser-k i{animation-name:spada;animation-duration:.45s}
.mkwyk{animation:odslon 1.2s cubic-bezier(.3,.7,.2,1) both}.linia span{animation:przewin .22s ease both}
.czeka{opacity:0}header{transition:transform .32s cubic-bezier(.2,.8,.2,1)}#minv,#minfv{display:inline-block}.gw{transition:color .2s}
}
.top3{background:var(--card);border:1px solid var(--lin);border-top:3px solid var(--amber);border-radius:14px;padding:12px 16px;margin:0 0 14px}
.top3-h{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}.top3-h h3{margin:0;font:700 20px var(--cond)}
.top3-pr{display:inline-block;font:700 13px var(--cond);background:var(--amber);color:#0E1A2B;border-radius:6px;padding:1px 6px;margin-right:6px;vertical-align:2px}
.top3-w{display:grid;grid-template-columns:26px minmax(150px,1.4fr) auto 110px;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--lin)}
.top3-w:first-child{border-top:0}.top3-n{display:grid;place-items:center;width:24px;height:24px;border-radius:50%;background:var(--bg);border:1px solid var(--lin);font:700 13px var(--cond)}
@media(max-width:700px){.top3-w{grid-template-columns:26px 1fr auto}.top3-w .ser-k{grid-column:2/-1}}
.serw{display:grid;grid-template-columns:minmax(120px,1.3fr) 110px auto 70px;align-items:center;gap:10px;padding:10px 0;border-top:1px solid var(--lin)}
@media(max-width:700px){.serw{grid-template-columns:1fr auto;}.ser-k{grid-column:1/-1}}
.ser-n b{display:block}.ser-n small,.ser-t small,.ser-w small{color:var(--mut);font-size:11px;display:block}.ser-t b{font:700 16px var(--cond)}
.ser-k{display:flex;gap:3px;flex-wrap:wrap}.ser-k i{display:grid;place-items:center;min-width:22px;height:24px;border-radius:5px;font:700 13px var(--cond);font-style:normal;background:rgba(127,127,127,.18)}.ser-k i.t{background:#2FA86B;color:#fff}.ser-k i.b{background:transparent;border:1px dashed var(--lin)}
.ser-w{text-align:right}.ser-w b{font:700 18px var(--cond);color:#2FA86B}
.labwrap{padding:10px 14px 14px;border-top:1px solid var(--lin)}.mecz.zw .labwrap{display:none}
.labbtn{width:100%;padding:10px;border-radius:10px;border:1px dashed var(--lin);background:var(--bg);color:var(--txt);font:600 17px var(--cond);cursor:pointer}
.tz{overflow-x:auto;border:1px solid var(--lin);border-radius:12px}
.tz table{border-collapse:separate;border-spacing:3px;font-size:13px;width:max-content;min-width:100%}
.tz th,.tz td{padding:6px 4px;text-align:center;white-space:nowrap}
.tz th{font-weight:700;color:var(--txt);font-size:13px;min-width:58px}
.tz th small{display:block;font-weight:400;color:var(--mut);font-size:11px;max-width:64px;margin:auto;overflow:hidden;text-overflow:ellipsis}
.tz td:first-child,.tz th:first-child{position:sticky;left:0;background:var(--card);text-align:left;z-index:1;max-width:140px;overflow:hidden;text-overflow:ellipsis;padding-left:8px;font-weight:600}
.tz td{font:700 17px/1.1 var(--cond);border-radius:8px}.tz td small{display:block;font:400 10px var(--sans,system-ui);color:var(--mut);margin-top:2px}
.tz td.t{background:#2FA86B;color:#fff}.tz td.t small{color:rgba(255,255,255,.8)}
.tz td.f{background:rgba(224,90,71,.16)}.tz td.n{color:var(--mut);font-weight:400}
.tz td.sr{font-size:17px}.tz .pw{display:inline-block;padding:3px 8px;border-radius:999px;font:700 14px var(--cond)}
.tz .pw.hi{background:#2FA86B;color:#fff}.tz .pw.mid{background:rgba(242,179,61,.25)}.tz .pw.lo{background:rgba(224,90,71,.2)}
.lab{margin-top:12px}.lab .seg,.nowe .seg,#lista .seg{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.nowe .linia,#lista .linia{display:flex;align-items:center;justify-content:center;gap:10px}
.nowe .linia button,#lista .linia button{width:38px;height:38px;border-radius:10px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);font-size:20px;cursor:pointer}
.nowe .linia span{font:700 26px var(--cond);min-width:64px;text-align:center}
.nowe .seg button,#lista .seg button,.lab .seg button{flex:0 0 auto;font:600 15px var(--cond);padding:5px 12px;border-radius:999px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);cursor:pointer}
.nowe .seg button.on,#lista .seg button.on,.lab .seg button.on{background:var(--amber);color:var(--amber-t);border-color:var(--amber)}
.lab .linia{display:flex;align-items:center;justify-content:center;gap:14px;margin:12px 0 4px}
.lab .linia button{width:44px;height:44px;border-radius:12px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);font-size:24px;cursor:pointer}
.lab .linia span{font:700 34px var(--cond);min-width:100px;text-align:center}
.lab .wyn{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:10px 0}
.lab .wyn div{background:var(--bg);border-radius:12px;padding:10px;text-align:center;font-size:14px}
.lab .wyn b{display:block;font:700 30px var(--cond)}.lab .wyn .pow b{color:var(--win)}.lab .wyn small{color:var(--mut);font-size:12px}
.lvrow{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin:4px 0 10px;font-size:14px}
.lvrow label{display:flex;align-items:center;gap:6px}
.lvin{font:700 16px var(--cond);padding:6px 8px;border-radius:8px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);text-align:center}
.kursl{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:13px;color:var(--mut);margin:4px 0 12px}
.kursl input{width:80px;padding:6px 8px;border-radius:8px;border:1px solid var(--lin);background:var(--bg);color:var(--txt);font:600 16px var(--cond)}
.valb{background:var(--amber);color:var(--amber-t);font-weight:700;padding:2px 8px;border-radius:6px}
.hist .r{display:grid;grid-template-columns:96px 1fr 44px;align-items:center;gap:8px;margin:8px 0;font-size:13px}
.hist .n{color:var(--mut);line-height:1.2}.hist .n small{font-size:11px}
.kropki{display:flex;gap:4px;align-items:flex-end;height:40px;position:relative}
.kropki i{flex:1;max-width:28px;border-radius:3px 3px 0 0;background:#3a4f6d;cursor:pointer}.kropki i.t{background:var(--win)}
.kropki i.wyb{outline:2px solid var(--amber);outline-offset:1px}
.zsel{width:100%;margin:0 0 8px;font:600 15px var(--cond);padding:8px 10px;border-radius:10px;border:1px solid var(--lin);background:var(--bg);color:var(--txt)}
.gw{background:none;border:0;font-size:20px;line-height:1;color:var(--mut);cursor:pointer;padding:2px 6px;margin-left:auto;margin-right:22px}.gw.on{color:#F2B33D}
.kropki .lin{position:absolute;left:0;right:0;border-top:2px dashed var(--amber);pointer-events:none}
.hist .r b{font:700 16px var(--cond);text-align:right}
.barinfo{min-height:38px;background:var(--bg);border-radius:8px;padding:8px 10px;font-size:13px;color:var(--mut)}.barinfo b{color:var(--txt)}
#stan .k{background:var(--card);border:1px solid var(--lin);border-radius:14px;padding:14px 16px}
#stan .m{color:var(--mut);font-size:13px}#stan ul{padding-left:18px}
.stan-g{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.stan-g div{background:var(--bg);border-radius:10px;padding:10px 12px}.stan-g b{font-family:var(--cond);font-size:20px;display:block}
.ok{color:var(--win)}.zle{color:var(--loss)}
@media(max-width:640px){
.sb{grid-template-columns:1fr 1fr;gap:6px 10px}.sb .t{font-size:20px}.xg{grid-column:1/-1;grid-row:2}
.brand{font-size:21px}.czas{font-size:12px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style></head><body>
<header><div class="bar1"><img src="ikona2-192.png" alt=""><span class="brand">Prognozy</span>
<span class="czas">Aktualizacja<br>__DATA__</span></div>
<nav class="taby" id="taby"><button class="tab on" data-tab="mecze">Mecze</button><button class="tab" data-tab="moje">Moje kupony</button><button class="tab" data-tab="td">Typy dnia</button><button class="tab" data-tab="zaw">Zawodnicy</button><button class="tab" data-tab="an">Statystyki</button><button class="tab" data-tab="spec">Specjalne</button><button class="tab" data-tab="vb">Value bety</button>
<button class="tab" data-tab="gen">Generator</button><a class="tab" href="rozliczenie.html">Rozliczenie</a>__BT__
<button class="tab" data-tab="stan">Stan danych</button><a class="tab" href="#" id="dzwonek">&#x1F514;</a></nav>
<div class="kpi" id="kpi"></div>
<div id="pushpanel" class="k" style="display:none;margin:8px 0;padding:12px;border:1px solid var(--lin);border-radius:10px;background:var(--bg);font-size:13px"></div>
<button id="filtrTog" class="ftog" aria-expanded="true" aria-controls="filtrBox"><span>&#x2699;&#xFE0F; Filtry</span><small id="filtrInfo"></small><i aria-hidden="true">&#9662;</i></button>
<div id="filtrBox" class="fbox"><div class="fin"><div id="filtrDet">
<div class="filtry">
<label>Min. prawd. <input type="range" id="min" min="50" max="95" value="60"> <b id="minv">60</b>%</label>
<label>Min. forma <input type="range" id="minf" min="0" max="100" step="10" value="0"> <b id="minfv">0</b>%</label>
<label><input type="checkbox" id="val"> tylko VALUE</label>
<label>Sortuj <select id="sort">
<option value="p">prawdopodobieństwo</option>
<option value="t">data i godzina meczu</option>
<option value="kd">kurs: od najwyższego</option>
<option value="kr">kurs: od najniższego</option>
<option value="rd">kurs rynku: od najwyższego</option>
<option value="f">forma (średnia obu drużyn)</option>
<option value="h">H2H</option></select></label>
<label>Liga <select id="liga"><option value="">wszystkie</option></select></label>
<label id="katL">Typy <select id="kat"><option value="">wszystkie</option><option value="mecz">cały mecz</option>
<option value="druz">statystyki drużyn</option><option value="gosp">tylko gospodarz</option><option value="gosc">tylko gość</option></select></label>
<label><input type="checkbox" id="razem"> wszystkie typy w jednej liście</label>
<input type="search" id="szukaj" placeholder="Szukaj drużyny lub ligi">

</div></div>
<div class="chipy" id="chipy">
<button class="chip on" data-rk="">Wszystkie</button><button class="chip" data-rk="wynik">&#x1F3C6; Wynik</button>
<button class="chip" data-rk="bramki">&#x26BD; Bramki</button><button class="chip" data-rk="rozne">&#x1F6A9; Rożne</button>
<button class="chip" data-rk="kartki">&#x1F7E8; Kartki</button><button class="chip" data-rk="strzaly">&#x1F3AF; Strzały</button><button class="chip" data-rk="faule">&#x1F9B5; Faule</button></div>
<div class="chipy" id="dni"></div></div></div></header>
<main><p class="leg panel-ukryty">Forma = ile razy dany typ wszedł w ostatnich __N__ meczach drużyny (dla gościa z jego perspektywy). H2H = w bezpośrednich meczach z 5 sezonów. Kolory: zielony = częściej, pomarańczowy = rzadziej.</p>
<details id="vb" open><summary>&#x1F48E; Value bety</summary>
<div class="kform"><label><input type="checkbox" id="vpod"> uwzględnij podatek 12%</label>
<label>min. przewaga <input type="number" id="vmin" value="5" min="0" max="100" style="width:60px">%</label>
<label>min. szansa <input type="number" id="vpmin" value="30" min="1" max="99" style="width:60px">%</label>
<label>Sortuj <select id="vsort"><option value="ev">przewaga</option>
<option value="kd">kurs: od najwyższego</option><option value="kr">kurs: od najniższego</option>
<option value="p">szansa</option><option value="t">data meczu</option></select></label>
<label>maks. przewaga <input type="number" id="vmax" value="40" min="5" max="1000" style="width:60px">%</label></div>
<div class="wrap" id="vlista"></div>
<p class="knot">Value bet = kurs u bukmachera wyższy, niż wynika ze statystyk. Przewaga = szansa &times; kurs &minus; 1. Przy podatku 12% potrzeba ok. 14% przewagi, żeby wyjść na plus. Pojedynczy value bet i tak często przegrywa: zysk pojawia się dopiero przy wielu takich zakładach. Bardzo duża przewaga (np. +100%) to prawie zawsze błąd modelu, a nie okazja: bukmacher wie o składach, kontuzjach i formie więcej niż statystyka - dlatego domyślnie ukrywam przewagi powyżej 40%.</p></details>
<details id="gen" open><summary>&#x1F3B2; Generator kuponów</summary>
<div class="kform">
<label>min. prawd. typu <input type="number" id="gmin" value="70" min="50" max="99">%</label>
<label>maks. zdarzeń <input type="number" id="gmax" value="6" min="1" max="20"></label>
<label>kursy kuponów <input type="text" id="gcele" value="2, 4, 8, 20" style="width:110px"></label>
<button class="kbt" id="ggen">Generuj</button></div>
<p class="knot" style="margin-top:0">Generator bierze pod uwagę filtry u góry strony (rodzaj typów, wyszukiwarkę). Każdy kupon to inne zdarzenia, gdy tylko się da. Pomija zawodników niepewnych. Średnia strata: 12% podatku i to, co oddały typy 60%+ w backteście 8702 meczów.</p>
<div class="gprop" id="gprop"></div></details>
<div id="lista"></div>
<section id="moje" class="panel-ukryty nowe"></section><section id="td" class="panel-ukryty nowe"></section><section id="an" class="panel-ukryty nowe"></section><section id="spec" class="panel-ukryty nowe"></section>
<section id="stan" class="panel-ukryty"></section></main>
<button id="kbtn">&#x1F3AB; Kupon (0)</button>
<div id="kpanel"><h2>Kreator kuponu</h2>
<div class="kform"><b style="color:var(--txt)">Zbuduj automatycznie:</b>
<label>kurs ok. <input type="number" id="acel" value="3" step="0.1" min="1.1"></label>
<label>min. prawd. typu <input type="number" id="amin" value="75" min="50" max="99">%</label>
<label>maks. zdarzeń <input type="number" id="amax" value="5" min="1" max="20"></label>
<button class="kbt" id="auto">Zbuduj</button></div>
<div class="knot" id="anot"></div>
<div id="kpoz"></div>
<div class="kform"><label>Stawka <input type="number" id="stawka" value="10" min="1" step="1"> zł</label></div>
<div class="ksum" id="ksum"></div>
<div><button class="kbt" id="postaw">Zapisz jako postawiony</button> <button class="kbt sz" id="kopiuj">Kopiuj kupon</button><button class="kbt sz" id="czysc">Wyczyść</button></div>
<p class="knot">Kurs w polu możesz zmienić na kurs ze swojego bukmachera. Podatek: 12% od stawki, a od wygranej powyżej 2280 zł dodatkowo 10%. Szansa kuponu to iloczyn szans typów (zakłada, że mecze są niezależne). Z jednego meczu można wziąć tylko jeden typ.</p></div>
<script>
const D=__JSON__;
const ID={};D.forEach((m,i)=>m.typy.forEach((x,j)=>{x.m=m;x.mi=i;x.id=i+"-"+j;x.kl=m.h+"|"+m.g+"|"+x.typ;ID[x.id]=x}));
const K=new Map(); // id -> kurs wpisany
const zapisz=()=>{try{localStorage.setItem("kupon",JSON.stringify([...K].map(([id,k])=>[ID[id].kl,k])));localStorage.setItem("stawka",stawka.value)}catch(e){}};
function wczytaj(){try{const z=JSON.parse(localStorage.getItem("kupon")||"[]");const po={};Object.values(ID).forEach(x=>po[x.kl]=x);
for(const [kl,k] of z)if(po[kl])K.set(po[kl].id,k);const s=localStorage.getItem("stawka");if(s)stawka.value=s}catch(e){}}
function dodaj(id){const x=ID[id];if(K.has(id)){K.delete(id)}else{for(const k of [...K.keys()])if(ID[k].mi===x.mi)K.delete(k);
K.set(id,x.rynek||x.kurs)}zapisz();rys();kupon()}
function kupon(){if(kbtn.dataset.n!==undefined&&+kbtn.dataset.n!==K.size){kbtn.classList.remove("puls");void kbtn.offsetWidth;kbtn.classList.add("puls")}
kbtn.dataset.n=K.size;kbtn.innerHTML=`&#x1F3AB; Kupon (${K.size})`;
if(!K.size){kpoz.innerHTML='<p class="knot">Kliknij „+” przy typie albo zbuduj kupon automatycznie.</p>';ksum.innerHTML="";return}
let P=1,KU=1;kpoz.innerHTML=[...K].map(([id,k])=>{const x=ID[id];P*=x.p/100;KU*=+k||1;
return`<div class="kp"><button class="x" data-us="${id}">&times;</button><span class="mm">${x.m.liga} &middot; ${x.m.data} ${x.m.godz}</span><br>
<b>${x.m.h} &ndash; ${x.m.g}</b><br>${x.typ} &middot; <span class="p ${kl(x.p)}" style="min-width:0;padding:0 6px">${x.p}%</span>
&middot; kurs <input type="number" step="0.01" min="1.01" value="${(+k).toFixed(2)}" data-kurs="${id}"> <span class="mm">(uczciwy ${x.kurs.toFixed(2)})</span></div>`}).join("");
const st=+stawka.value||0,brutto=st*0.88*KU,pod=brutto>2280?brutto*0.1:0,netto=brutto-pod,ev=P*KU*0.88;
ksum.innerHTML=`<span>Zdarzeń</span><b>${K.size}</b><span>Łączny kurs</span><b>${KU.toFixed(2)}</b>
<span>Szansa kuponu (ze statystyk)</span><b>${(P*100).toFixed(1)}%</b><span>Uczciwy kurs kuponu</span><b>${(1/P).toFixed(2)}</b>
<span>Możliwa wygrana (po podatku 12%)</span><b>${brutto.toFixed(2)} zł</b>${pod?`<span>Podatek od wygranej 10%</span><b>-${pod.toFixed(2)} zł</b>`:""}
<span>Na rękę</span><b style="font-size:15px">${netto.toFixed(2)} zł</b>
<span>Zwrot, jeśli dostaniesz dokładnie te kursy</span><b style="color:${ev>=1?"#00b050":"#e46c0a"}">${(ev*100).toFixed(0)}%</b>${ostrz(K.size,st||10)}`}
kbtn.onclick=()=>kpanel.classList.toggle("otw");
document.addEventListener("click",e=>{const b=e.target.closest("[data-id]");if(b){dodaj(b.dataset.id);return}
const u=e.target.closest("[data-us]");if(u){K.delete(u.dataset.us);zapisz();rys();kupon()}});
document.addEventListener("change",e=>{const i=e.target.closest("[data-kurs]");if(i){K.set(i.dataset.kurs,+i.value||1);zapisz();kupon()}});
stawka.addEventListener("input",()=>{zapisz();kupon()});
czysc.onclick=()=>{K.clear();zapisz();rys();kupon();anot.textContent=""};
kopiuj.onclick=()=>{let KU=1;const t=[...K].map(([id,k])=>{const x=ID[id];KU*=+k;return`${x.m.data} ${x.m.godz} ${x.m.h} - ${x.m.g}: ${x.typ} @ ${(+k).toFixed(2)}`});
t.push(`Kurs łączny: ${KU.toFixed(2)}`);const txt=t.join("\\n");
(navigator.clipboard?navigator.clipboard.writeText(txt):Promise.reject()).then(()=>kopiuj.textContent="Skopiowano!",()=>{prompt("Skopiuj:",txt)});
setTimeout(()=>kopiuj.textContent="Kopiuj kupon",2000)};
function buduj(cel,mn,mx,wyklucz=new Set(),los=0){const q=szukaj.value.toLowerCase();
const r=x=>x.p*(1+(Math.random()-.5)*los);
const mecze=D.filter((m,i)=>!wyklucz.has(i)&&(!q||(m.h+" "+m.g+" "+m.liga).toLowerCase().includes(q)))
.map(m=>m.typy.filter(x=>x.p>=mn&&pasujeKat(x)&&!x.uw).map(x=>({x,k:x.rynek||x.kurs,s:r(x)}))).filter(c=>c.length);
let best=null;
for(let n=1;n<=Math.min(mx,mecze.length);n++){const prog=Math.pow(cel,1/n)*0.97;
const wyb=mecze.map(c=>c.filter(z=>z.k>=prog).sort((a,b)=>b.s-a.s)[0]).filter(Boolean).sort((a,b)=>b.s-a.s).slice(0,n);
if(wyb.length<n)continue;const KU=wyb.reduce((s,z)=>s*z.k,1),P=wyb.reduce((s,z)=>s*z.x.p/100,1);
if(KU>=cel*0.9&&(!best||P>best.P))best={wyb,KU,P}}
if(!best){if(!mecze.length)return null;const wyb=mecze.map(c=>c.sort((a,b)=>b.k-a.k)[0]).sort((a,b)=>b.x.p-a.x.p).slice(0,mx);
best={wyb,KU:wyb.reduce((s,z)=>s*z.k,1),P:wyb.reduce((s,z)=>s*z.x.p/100,1),brak:true}}
return best}
auto.onclick=()=>{const cel=+acel.value||3,best=buduj(cel,+amin.value||75,+amax.value||5);
K.clear();if(best)for(const z of best.wyb)K.set(z.x.id,z.k);
anot.textContent=!best?"Brak typów spełniających warunki - obniż min. prawdopodobieństwo.":
best.brak?`Nie da się dojść do kursu ${cel} - wzięto najwyższe dostępne (kurs ${best.KU.toFixed(2)}). Obniż min. prawdopodobieństwo albo zwiększ liczbę zdarzeń.`:
`Dobrano ${K.size} zdarz. tak, żeby przy kursie ok. ${cel} szansa kuponu była najwyższa (${(best.P*100).toFixed(0)}%). Sprawdź kursy u bukmachera.`;
zapisz();rys();kupon()};
// ile średnio wraca z kuponu: 12% podatku + średnio 4,4% straty na każdym zdarzeniu
// (backtest 8702 meczów: 4109 typów z szansą 60%+ po średnich kursach oddało 95,6% stawki bez podatku)
const ostrz=(n,st)=>{if(!n)return"";const z=k=>.88*Math.pow(.956,k),zl=k=>Math.round(st*(1-z(k))*100)/100,f=x=>x.toLocaleString("pl",{maximumFractionDigits:2});
return`<p class="ostrz${n>=5?" moc":""}">&#x26A0;&#xFE0F; Kupon z ${n} ${odm(n,"zdarzeniem","zdarzeniami","zdarzeniami")}: średnio tracisz <b>${f(zl(n))} zł</b> z każdych ${f(st)} zł (${Math.round((1-z(n))*100)}%).${n>2?` Przy 2 zdarzeniach ${f(zl(2))} zł.`:""}</p>`};
const NAZWY_POZ=c=>c<=2.5?"Pewny":c<=5?"Średni":c<=12?"Odważny":"Ryzykowny";
let PROP=[];
function karta(i){const g=PROP[i];if(!g.b)return`<div class="gk"><h3>${NAZWY_POZ(g.cel)} (kurs ~${g.cel})</h3><p class="mm">Za mało typów przy tych ustawieniach.</p></div>`;
const st=+stawka.value||10,br=st*.88*g.b.KU,netto=br>2280?br*.9:br;
return`<div class="gk"><h3><span>${NAZWY_POZ(g.cel)} (kurs ~${g.cel})</span><span class="p ${kl(g.b.P*100)}" style="min-width:0">${(g.b.P*100).toFixed(0)}%</span></h3>
<ul>${g.b.wyb.map(z=>`<li><b>${z.x.m.h} &ndash; ${z.x.m.g}</b>: ${z.x.typ} @ ${z.k.toFixed(2)} <span class="mm">(${z.x.p}%) &middot; ${z.x.m.data} ${z.x.m.godz}</span></li>`).join("")}</ul>
<div>Kurs <b>${g.b.KU.toFixed(2)}</b> &middot; ${st} zł &rarr; <b>${netto.toFixed(2)} zł</b>${g.b.brak?' <span class="mm">(nie doszło do celu)</span>':""}</div>${ostrz(g.b.wyb.length,st)}
<button class="kbt" data-wez="${i}">Weź ten kupon</button><button class="kbt sz" data-losuj="${i}">&#x1F3B2; Losuj inny</button></div>`}
function generuj(){const mn=+gmin.value||70,mx=+gmax.value||6;
const cele=gcele.value.split(/[;,\\s]+/).map(Number).filter(x=>x>1).slice(0,8);
const uzyte=new Set();PROP=cele.map(cel=>{let b=buduj(cel,mn,mx,uzyte);if(!b||b.brak)b=buduj(cel,mn,mx)||b;
if(b)b.wyb.forEach(z=>uzyte.add(z.x.mi));return{cel,b}});
gprop.innerHTML=PROP.map((_,i)=>karta(i)).join("")}
ggen.onclick=generuj;
gprop.addEventListener("click",e=>{const w=e.target.closest("[data-wez]"),l=e.target.closest("[data-losuj]");
if(w){const g=PROP[+w.dataset.wez];K.clear();g.b.wyb.forEach(z=>K.set(z.x.id,z.k));zapisz();rys();kupon();kpanel.classList.add("otw")}
if(l){const i=+l.dataset.losuj,g=PROP[i],stare=g.b?new Set(g.b.wyb.map(z=>z.x.mi)):new Set();
let b=null;for(let t=0;t<12&&!b;t++){const c=buduj(g.cel,+gmin.value||70,+gmax.value||6,new Set(),0.5);
if(c&&!c.brak&&c.wyb.some(z=>!stare.has(z.x.mi)||!K.has(z.x.id)))b=c}
const c2=b||buduj(g.cel,+gmin.value||70,+gmax.value||6,stare);if(c2)g.b=c2;
gprop.children[i].outerHTML=karta(i)}});
const seria=x=>x.kat==="zaw"?`${x.uw?`<br><span class="uw">&#x26A0;&#xFE0F; ${esc(x.uw)}</span>`:""}<br><span class="mm">${x.seria>=2?`&#x1F525; seria ${x.seria} &middot; `:""}ostatnie: ${x.ost}</span>`:"";
const wiersz=x=>`<td class="c-btn"><button class="dod${K.has(x.id)?" on":""}" data-id="${x.id}" title="Dodaj do kuponu">${K.has(x.id)?"&#10003;":"+"}</button></td><td class="c-typ">${x.typ}${seria(x)}</td><td class="c-p"><span class="p ${kl(x.p)}">${x.p}%</span></td><td class="c-br"></td><td class="c-x" data-l="uczciwy">${x.kurs.toFixed(2)}</td>
<td class="c-x" data-l="kurs">${x.rynek?x.rynek.toFixed(2):"-"} ${x.value?'<span class="val">VALUE</span>':""}${x.k0?`<br><span class="mm" style="color:${x.k0>x.rynek?"#00b050":"#e0533d"}">${x.k0>x.rynek?"&#x2193;":"&#x2191;"} było ${x.k0.toFixed(2)}</span>`:""}${x.buk?`<br><span class="mm">${x.buk}</span>`:""}</td><td class="c-x" data-l="${x.m.h}">${st(x.fh)}</td><td class="c-x" data-l="${x.m.g}">${st(x.fg)}</td><td class="c-x" data-l="H2H">${st(x.h2h)}</td>`;
const kl=p=>p>=80?"z1":p>=70?"z2":p>=60?"z3":"z4";
const kol=q=>q>=.8?"#00b050":q>=.6?"#92d050":q>=.4?"#ffd84d":"#f4a582";
function st(s){if(!s[1])return'<span style="color:var(--mut)">-</span>';const q=s[0]/s[1];
return`<span class="st">${s[0]}/${s[1]}<span class="bar"><i style="width:${q*100}%;background:${kol(q)}"></i></span></span>`}
const r=s=>s[1]?s[0]/s[1]:-1;
const KLUCZ={p:x=>-x.p,t:x=>x.m.ts,kd:x=>-x.kurs,kr:x=>x.kurs,rd:x=>-(x.rynek||0),f:x=>-((r(x.fh)+r(x.fg))/2),h:x=>-r(x.h2h)};
const sortuj=a=>a.sort((x,y)=>KLUCZ[sort.value](x)-KLUCZ[sort.value](y)||y.p-x.p);
// zwijane bloki: stan trzymany osobno, więc przetrwa przerysowanie i odświeżenie strony
const ZB=new Set((()=>{try{return JSON.parse(localStorage.getItem("zwiniete")||"[]")}catch(e){return[]}})());
const zbBtn=(k,t)=>`<button class="zbb" data-zbt="${k}" aria-expanded="${!ZB.has(k)}" aria-label="Zwiń lub rozwiń">${t?`<span>${t}</span>`:""}<i aria-hidden="true">&#9662;</i></button>`;
const zbUstaw=()=>document.querySelectorAll("[data-zb]").forEach(b=>{const z=ZB.has(b.dataset.zb);if(b.classList.contains("zbz")!==z)b.classList.toggle("zbz",z)});
document.addEventListener("click",e=>{const b=e.target.closest("[data-zbt]");if(!b)return;const k=b.dataset.zbt;ZB.has(k)?ZB.delete(k):ZB.add(k);
b.setAttribute("aria-expanded",!ZB.has(k));zbUstaw();try{localStorage.setItem("zwiniete",JSON.stringify([...ZB].filter(x=>!x.startsWith("td")&&!x.startsWith("s|"))))}catch(e){}});
document.addEventListener("DOMContentLoaded",()=>{zbUstaw();new MutationObserver(zbUstaw).observe(document.querySelector("main"),{childList:true,subtree:true})});
const odm=(n,a,b,c)=>n===1?a:(n%10>=2&&n%10<=4&&(n%100<10||n%100>=20)?b:c);
const esc=t=>String(t==null?"":t).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let RK="",DZIEN="",TYLKO_UL=false,UL=new Set(),TRYB="mecze";   // TRYB: zakładka Mecze albo Zawodnicy
try{UL=new Set(JSON.parse(localStorage.getItem("ulubione")||"[]"))}catch(e){}
const mkey=m=>m.h+"|"+m.g+"|"+m.data;
const brakTxt=()=>TYLKO_UL&&![...UL].some(k=>D.some(m=>mkey(m)===k))?'<p>Nie masz jeszcze ulubionych meczów. Dotknij &#9734; przy meczu, żeby go dodać.</p>':'<p>Brak typów przy tych filtrach.</p>';
const zapiszUl=()=>{try{localStorage.setItem("ulubione",JSON.stringify([...UL].filter(k=>D.some(m=>mkey(m)===k))))}catch(e){}};
const pasujeKat=x=>(!TYLKO_UL||UL.has(mkey(x.m)))&&(!liga.value||x.m.liga===liga.value)&&(!DZIEN||x.m.data===DZIEN)&&(!RK||x.rk===RK)&&(!kat.value||x.kat===kat.value||(kat.value==="druz"&&(x.kat==="gosp"||x.kat==="gosc")));
// ligi: lista z liczbą meczów
(()=>{const L={};D.forEach(m=>L[m.liga]=(L[m.liga]||0)+1);
liga.innerHTML='<option value="">wszystkie</option>'+Object.keys(L).sort().map(l=>`<option value="${l}">${l} (${L[l]})</option>`).join("")})();
// dni: przyciski z datami meczów
const ts=(d,g)=>{const [dd,mm,rr]=(d||"").split("/").map(Number),[hh,mi]=(g||"00:00").split(":").map(Number);return rr?new Date(rr,mm-1,dd,hh||0,mi||0).getTime():0};
D.forEach(m=>m.ts=ts(m.data,m.godz));
(()=>{const DNI=["Nd","Pn","Wt","Śr","Cz","Pt","So"],dz=new Date();dz.setHours(0,0,0,0);
const daty=[...new Set(D.map(m=>m.data).filter(Boolean))].sort((a,b)=>ts(a)-ts(b));
const ety=d=>{const t=new Date(ts(d)),r=Math.round((t-dz)/864e5),dm=d.slice(0,5).replace("/",".");
return r===0?`Dziś ${dm}`:r===1?`Jutro ${dm}`:`${DNI[t.getDay()]} ${dm}`};
dni.innerHTML=`<button class="chip on" data-dz="">&#x1F4C5; Wszystkie dni</button>`+daty.map(d=>{
const n=D.filter(m=>m.data===d).length;return`<button class="chip" data-dz="${d}">${ety(d)} <span style="opacity:.7">(${n})</span></button>`}).join("")+
`<button class="chip" id="ulChip" aria-pressed="false">&#x2B50; Ulubione <span style="opacity:.7">(${[...UL].filter(k=>D.some(m=>mkey(m)===k)).length})</span></button>`;
ulChip.addEventListener("click",()=>{TYLKO_UL=!TYLKO_UL;ulChip.classList.toggle("on",TYLKO_UL);ulChip.setAttribute("aria-pressed",TYLKO_UL);rys()});
dni.addEventListener("click",e=>{const c=e.target.closest("[data-dz]");if(!c)return;DZIEN=c.dataset.dz;
dni.querySelectorAll("[data-dz]").forEach(b=>b.classList.toggle("on",b===c));rys()})})();
lista.addEventListener("click",e=>{const b=e.target.closest("[data-ul]");if(!b)return;const k=b.dataset.ul;
UL.has(k)?UL.delete(k):UL.add(k);zapiszUl();ulChip.querySelector("span").textContent=`(${[...UL].filter(k=>D.some(m=>mkey(m)===k)).length})`;
if(TYLKO_UL)rys();else{b.classList.toggle("on",UL.has(k));b.innerHTML=UL.has(k)?"&#9733;":"&#9734;";b.setAttribute("aria-label",UL.has(k)?"Usuń z ulubionych":"Dodaj do ulubionych")}});
chipy.addEventListener("click",e=>{const c=e.target.closest("[data-rk]");if(!c)return;RK=c.dataset.rk;
chipy.querySelectorAll(".chip").forEach(b=>b.classList.toggle("on",b===c));rys()});
function value(){const pod=vpod.checked?0.88:1,mn=(+vmin.value||0)/100,pm=+vpmin.value||0;
const t=D.flatMap(m=>m.typy).filter(x=>x.rynek&&x.p>=pm&&pasujeKat(x)).map(x=>({x,ev:x.p/100*x.rynek*pod-1})).filter(z=>z.ev>=mn&&z.ev<=(+vmax.value||40)/100);
const VS={ev:(a,b)=>b.ev-a.ev,kd:(a,b)=>b.x.rynek-a.x.rynek,kr:(a,b)=>a.x.rynek-b.x.rynek,p:(a,b)=>b.x.p-a.x.p,t:(a,b)=>a.x.m.ts-b.x.m.ts};
t.sort((a,b)=>VS[vsort.value](a,b)||b.ev-a.ev);
vlista.innerHTML=t.length?`<table><tr><th></th><th>Mecz</th><th>Typ</th><th>Szansa</th><th>Uczciwy kurs</th><th>Kurs</th><th>Przewaga</th></tr>
${t.map(({x,ev})=>`<tr><td class="c-btn"><button class="dod${K.has(x.id)?" on":""}" data-id="${x.id}">${K.has(x.id)?"&#10003;":"+"}</button></td>
<td class="c-m"><b>${x.m.h} &ndash; ${x.m.g}</b><br><span class="mm">${x.m.liga} &middot; ${x.m.data} ${x.m.godz}</span></td><td class="c-typ">${x.typ}</td>
<td class="c-p"><span class="p ${kl(x.p)}">${x.p}%</span></td><td class="c-br"></td><td class="c-x" data-l="uczciwy">${x.kurs.toFixed(2)}</td><td class="c-x" data-l="kurs"><b>${x.rynek.toFixed(2)}</b>${x.buk?` <span class="mm">${x.buk}</span>`:""}</td>
<td class="c-x plus" data-l="przewaga">+${(ev*100).toFixed(1)}%</td></tr>`).join("")}</table>`:'<p class="knot">Brak value betów przy tych ustawieniach. Kursy bukmacherów są tylko dla 1X2 i goli (więcej rynków z kluczem The Odds API).</p>'}
for(const e of [vpod,vmin,vpmin,vmax,vsort])e.addEventListener("input",value);
function rys(){value();const mn=+min.value,mf=+minf.value/100,v=val.checked,q=szukaj.value.toLowerCase();
minv.textContent=mn;minfv.textContent=minf.value;let html="";
const ok=x=>(TRYB==="zaw"?x.kat==="zaw":x.kat!=="zaw")&&pasujeKat(x)&&x.p>=mn&&(!v||x.value)&&(!mf||[x.fh,x.fg].every(s=>s[1]&&s[0]/s[1]>=mf));
const pasuje=m=>!q||(m.h+" "+m.g+" "+m.liga).toLowerCase().includes(q);
if(razem.checked){const t=sortuj(D.filter(pasuje).flatMap(m=>m.typy.filter(ok)));
lista.innerHTML=t.length?`<div class="mecz"><div class="wrap"><table><tr><th></th><th>Mecz</th><th>Typ</th><th>Prawd.</th><th>Uczciwy kurs</th><th>Kurs rynku</th><th>Forma gosp.</th><th>Forma gościa</th><th>H2H</th></tr>
${t.map(x=>`<tr>${wiersz(x).replace("</td>",`</td><td class="c-m"><b>${x.m.h} &ndash; ${x.m.g}</b><br><span style="color:var(--mut);font-size:11px">${x.m.liga} &middot; ${x.m.data} ${x.m.godz}</span></td>`)}</tr>`).join("")}</table></div></div>`:brakTxt();return}
const mecze=D.filter(pasuje).map(m=>({m,t:sortuj(m.typy.filter(ok))})).filter(z=>z.t.length);
if(sort.value!=="p")mecze.sort((a,b)=>KLUCZ[sort.value](a.t[0])-KLUCZ[sort.value](b.t[0]));
for(const {m,t} of mecze){const mk=m.h+"|"+m.g+"|"+m.data,zw=ZWIN_DOM!==PRZEL.has(mk),naj=t[0];
const xs_=m.lh+m.la||1;
html+=`<div class="mecz${zw?" zw":""}" data-mk="${mk}"><div class="top"><span class="strz">${zw?"&#9656;":"&#9662;"}</span>
<div class="meta"><span class="godz">${m.godz||"--:--"}</span><span>${m.data.slice(0,5).replace("/",".")}</span><span class="liga">${m.liga}</span><button class="gw${UL.has(mk)?" on":""}" data-ul="${mk}" aria-label="${UL.has(mk)?"Usuń z ulubionych":"Dodaj do ulubionych"}">${UL.has(mk)?"&#9733;":"&#9734;"}</button></div>
<div class="sb"><div class="t">${m.h}</div><div class="xg"><span class="h">${m.lh.toFixed(2)}</span><div class="xgbar"><i style="width:${(m.lh/xs_*100).toFixed(0)}%"></i></div><span class="a">${m.la.toFixed(2)}</span><div class="xgl">oczekiwane gole</div></div><div class="t t2">${m.g}</div></div>${m.p1x2?`
<div class="wdl"><div class="wdlbar"><i class="w1" style="width:${m.p1x2[0]}%"></i><i class="wx" style="width:${m.p1x2[1]}%"></i><i class="w2" style="width:${m.p1x2[2]}%"></i></div>
<div class="wdlt"><span><b class="h">${m.p1x2[0]}%</b> wygrana ${m.h}</span><span><b>${m.p1x2[1]}%</b> remis</span><span><b class="a">${m.p1x2[2]}%</b> wygrana ${m.g}</span></div></div>`:""}
<div class="skrot">${naj.typ} <span class="p ${kl(naj.p)}" style="min-width:0;padding:0 8px">${naj.p}%</span> <span class="m">&middot; typów: ${t.length} &middot; dotknij, aby rozwinąć</span></div>
<div class="info">${m.kartki?`<span>Kartki ~<b>${m.kartki}</b></span>`:""}${m.rozne?`<span>Rożne ~<b>${m.rozne}</b></span>`:""}${m.sedzia?`<span>Sędzia: <b>${m.sedzia}</b></span>`:""}${m.z_kursow?`<span title="Jedna z drużyn gra w lidze spoza bazy danych">&#x2139;&#xFE0F; prognoza tylko z kursów bukmacherów</span>`:""}
<span>Najczęstsze wyniki: ${m.wyniki.join(", ")}</span></div>
<div class="info"><span>H2H: ${m.h2h.length?m.h2h.join(" &middot; "):"brak meczów"}</span></div></div>
${kontHTML(m)}<div class="wrap"><table><tr><th></th><th>Typ</th><th>Prawd.</th><th>Uczciwy kurs</th><th>Kurs rynku</th><th>Forma ${m.h}</th><th>Forma ${m.g}</th><th>H2H</th></tr>
${t.map(x=>`<tr>${wiersz(x)}</tr>`).join("")}
</table></div>${m.lab&&(TRYB!=="zaw"||m.lab.zaw)?`<div class="labwrap">${TRYB==="zaw"?`<button class="labbtn" data-tabopen="${mk}">&#x1F4CB; Tabela zawodników</button>
<div class="lab${TABOTW.has(mk)?"":" panel-ukryty"}" data-ztab="${mk}">${TABOTW.has(mk)?tabHTML(m):""}</div>
<button class="labbtn" style="margin-top:8px" data-labopen="${mk}">&#x1F527; Sprawdź linię zawodnika</button>`:`<button class="labbtn" data-labopen="${mk}">&#x1F527; Sprawdź własną linię</button>`}
<div class="lab${LABOTW.has(mk)?"":" panel-ukryty"}" data-lab="${mk}">${LABOTW.has(mk)?labHTML(m):""}</div>
${TRYB!=="zaw"?`<button class="labbtn" style="margin-top:8px" data-liveopen="${mk}">&#x23F1;&#xFE0F; Kalkulator na żywo</button>
<div class="lab${LIVEOTW.has(mk)?"":" panel-ukryty"}" data-live="${mk}">${LIVEOTW.has(mk)?liveHTML(m):""}</div>`:""}</div>`:""}</div>`}
const sub=TRYB==="zaw"?`<div class="seg zsub"><button class="${ZSUB==="typy"?"on":""}" data-zsub="typy">Typy na zawodników</button><button class="${ZSUB==="serie"?"on":""}" data-zsub="serie">Serie zawodników</button></div>`:"";
if(TRYB==="zaw"&&ZSUB==="serie"){lista.innerHTML=top3HTML()+sub+serieHTML();return}
lista.innerHTML=(TRYB==="zaw"?top3HTML():"")+sub+(html?`<div class="zwbar"><button class="kbt sz" id="zwAll">&#9656; Zwiń wszystkie</button><button class="kbt sz" id="rozAll">&#9662; Rozwiń wszystkie</button></div>`:"")+(html||brakTxt())}
// ================= TYPY DNIA =================
const TD_KAT={faule:["&#x1F9B5; Faule",13,"popełnia","wywalcza"],strzaly:["&#x1F3AF; Strzały",9,"oddaje","pozwala"],celne:["&#x1F945; Celne",11,"oddaje","pozwala"],rozne:["&#x1F6A9; Rożne",5,"ma","pozwala"]};
let TDK="faule";
const tdKat=t=>t.kat==="zaw"?null:/celne/i.test(t.typ)?"celne":TD_KAT[t.rk]?t.rk:null;
const fmt1=x=>x==null?"–":x.toFixed(1).replace(".",",");
const dzienTxt=d=>{const [dd,mm,rr]=d.split("/"),dt=new Date(+rr,+mm-1,+dd),dz=new Date();dz.setHours(0,0,0,0);const r=Math.round((dt-dz)/864e5);
return r===0?"dziś":r===1?"jutro":`${dd}.${mm}`};
function tdLista(k){const out=[];D.forEach(m=>{if(!m.lab)return;const naj=m.typy.filter(t=>tdKat(t)===k&&t.p>=65).sort((a,b)=>b.p-a.p)[0];if(naj)out.push([m,naj])});
return out.sort((a,b)=>b[1].p-a[1].p).slice(0,5)}
function tdDane(m,t,k){const [,i,cz1,cz2]=TD_KAT[k],L=+(/(powyżej|poniżej) ([0-9.]+)/.exec(t.typ)||[0,0,0])[2],pow=/powyżej/.test(t.typ);
const kto=t.typ.startsWith(m.h+":")?"H":t.typ.startsWith(m.g+":")?"A":"M";
const R={H:m.lab.hh.slice(0,20),A:m.lab.ha.slice(0,20)},sr_=(rows,c)=>sr(rows.map(r=>r[c]).filter(v=>v!=null));
const ok=v=>pow?v>L:v<L,ile=(rows,f)=>{const v=rows.map(f).filter(x=>x!=null&&!isNaN(x));return[v.filter(ok).length,v.length]};
const wier=[["H",m.h],["A",m.g]].map(([s_,n])=>{const inna=s_==="H"?"A":"H";
const traf=kto==="M"?ile(R[s_],r=>r[i]==null||r[i+1]==null?null:r[i]+r[i+1]):kto===s_?ile(R[s_],r=>r[i]):ile(R[s_],r=>r[i+1]);
return{n,s:s_,a:sr_(R[s_],i),b:sr_(R[s_],i+1),traf,glowna:kto===s_}});
const lam=(m.lab.lam||{})[k];const ocz=lam?(kto==="M"?lam[0]+lam[1]:lam[kto==="H"?0:1]):null;
const opisTraf=kto==="M"?`mecze ${pow?"powyżej":"poniżej"} ${L}`:`${pow?"powyżej":"poniżej"} ${L}`;
return{cz1,cz2,L,pow,kto,wier,ocz,opisTraf}}
function tdKarta(m,t,k,j){const d=tdDane(m,t,k);
const pill=([a,b])=>{const q=b?a/b:0;return`<span class="tdpill ${q>=.8?"hi":q>=.6?"mid":"lo"}"><i style="width:${q*100}%"></i><b>${a}/${b}</b></span>`};
const zk="td"+k+j;return`<article class="tdk" data-zb="${zk}"><div class="tdtop zbh"><span class="tdn">${j+1}</span><span class="tdliga">${m.liga}</span><span class="tdczas">${dzienTxt(m.data)} &middot; ${m.godz}</span>${zbBtn(zk,"")}</div>
<div class="tdmecz zbh">${m.h} <span>&ndash;</span> ${m.g}</div>
<div class="tdtyp zbh"><div class="tdtyp-l"><small>Typ</small><b>${t.typ}</b>${d.ocz!=null?`<span class="tdocz">model oczekuje <b>${fmt1(d.ocz)}</b></span>`:""}</div>
<div class="tdp ${t.p>=80?"hi":t.p>=70?"mid":""}"><b>${t.p.toFixed(0)}%</b><small>uczciwy ${t.kurs.toFixed(2)}${t.rynek?`<br>rynek ${t.rynek.toFixed(2)}`:""}</small></div></div>
<table class="tdst"><thead><tr><th></th><th>${d.cz1}</th><th>${d.cz2}</th><th>${d.kto==="M"?d.opisTraf:"linia weszła"}</th></tr></thead><tbody>
${d.wier.map(w=>`<tr class="${w.glowna?"gl":""}"><td>${w.n}${d.kto!=="M"&&!w.glowna?'<small>rywale</small>':""}</td><td>${fmt1(w.a)}</td><td>${fmt1(w.b)}</td><td>${pill(w.traf)}</td></tr>`).join("")}</tbody></table>
<p class="tdfoot">średnio na mecz, ostatnie ${Math.min(20,Math.max(m.lab.hh.length,m.lab.ha.length))} meczów${d.kto!=="M"?` &middot; przy rywalach: ile pozwalali ich przeciwnikom`:""}</p></article>`}
function tdHTML(){const ile=Object.fromEntries(Object.keys(TD_KAT).map(k=>[k,tdLista(k).length]));
const L=tdLista(TDK);
return`<div class="tdhead"><h2>Typy dnia</h2><p class="m">Najmocniejsze typy modelu na najbliższe dni, z uzasadnieniem ze statystyk obu drużyn. Najwyżej jeden typ na mecz.</p></div>
<div class="seg tdseg">${Object.entries(TD_KAT).map(([k,[n]])=>`<button class="${k===TDK?"on":""}" data-tdk="${k}">${n} <small>${ile[k]}</small></button>`).join("")}</div>
<div class="tdlista">${L.length?L.map(([m,t],j)=>tdKarta(m,t,TDK,j)).join(""):'<p class="m">Brak typów w tej kategorii na najbliższe dni.</p>'}</div>`}
// ================= STATYSTYKI (analiza meczu) =================
const AN_ST={gole:["Gole",3,"Strzelone","Stracone"],rozne:["Rzuty rożne",5,"Własne","Rywali"],strzaly:["Strzały",9,"Oddane","Rywali"],celne:["Strzały celne",11,"Oddane","Rywali"],faule:["Faule",13,"Popełnione","Wywalczone"],kartki:["Kartki",7,"Własne","Rywali"]};
const AN={liga:"",mk:"",st:"gole",tryb:"mecz",kier:">",lin:null,n:10};
const anMecze=()=>D.filter(m=>m.lab&&m.lab.hh&&m.lab.hh.length&&m.lab.ha&&m.lab.ha.length);
const mk_=m=>m.h+"|"+m.g+"|"+m.data;
function anWart(r,i){return AN.tryb==="mecz"?(r[i]==null||r[i+1]==null?null:r[i]+r[i+1]):AN.tryb==="wl"?r[i]:r[i+1]}
function anDomLinia(m){const i=AN_ST[AN.st][1],v=[...m.lab.hh.slice(0,AN.n),...m.lab.ha.slice(0,AN.n)].map(r=>anWart(r,i)).filter(x=>x!=null);
AN.lin=v.length?Math.floor(sr(v))+.5:2.5}
function anKarta(nazwa,rows,i){const R=rows.slice(0,AN.n).map(r=>[r,anWart(r,i)]).filter(x=>x[1]!=null);const ok=v=>AN.kier===">"?v>AN.lin:v<AN.lin;
const tr=R.filter(x=>ok(x[1])).length,mx=Math.max(AN.lin+1,...R.map(x=>x[1])),avg=sr(R.map(x=>x[1]));
const op=AN.tryb==="mecz"?"w meczu":AN.tryb==="wl"?AN_ST[AN.st][2].toLowerCase():AN_ST[AN.st][3].toLowerCase();
return{tr,n:R.length,avg,html:`<div class="ank"><div class="ank-h"><b>${nazwa}</b></div>
<div class="ank-big"><b>${tr}</b><span>/ ${R.length}</span></div><p class="m">meczów ${AN.kier===">"?"powyżej":"poniżej"} ${AN.lin.toFixed(1)} (${AN_ST[AN.st][0].toLowerCase()}, ${op})</p>
<div class="ank-pas"><i style="width:${R.length?tr/R.length*100:0}%"></i></div><p class="m ank-sr"><span>${R.length?Math.round(tr/R.length*100):0}% skuteczności linii</span><span>średnio ${fmt1(avg)}</span></p>
<div class="ank-wyk">${R.slice().reverse().map(([r,v])=>`<div class="ank-sl" title="${r[0]} ${r[2]?"u siebie":"wyjazd"} z ${r[1]}: ${v}"><i class="${ok(v)?"t":""}" style="height:${Math.max(4,v/mx*100)}%"></i><small>${v}</small></div>`).join("")}
<div class="ank-lin" style="bottom:calc(${AN.lin/mx*100}% * .82 + 18px)"><span>${AN.lin.toFixed(1)}</span></div></div>
<table class="ank-tab"><tr><th>Data</th><th>Rywal</th><th>Wynik</th><th>${AN_ST[AN.st][0]}</th><th></th></tr>
${R.map(([r,v])=>`<tr><td>${r[0].slice(0,5)}</td><td>${r[2]?"d":"w"} ${r[1]}</td><td>${r[3]}:${r[4]}</td><td><b>${v}</b></td><td class="${ok(v)?"dk t":"dk"}">${ok(v)?"&#9679;":"&#9675;"}</td></tr>`).join("")}</table></div>`}}
function anHTML(){const M=anMecze();if(!M.length)return'<p class="m">Brak meczów ze statystykami.</p>';
const ligi=[...new Set(M.map(m=>m.liga))];if(!ligi.includes(AN.liga))AN.liga=ligi[0];
const ML=M.filter(m=>m.liga===AN.liga);let m=ML.find(x=>mk_(x)===AN.mk);if(!m){m=ML[0];AN.mk=mk_(m);AN.lin=null}
const dost=Object.keys(AN_ST).filter(k=>[...m.lab.hh,...m.lab.ha].some(r=>r[AN_ST[k][1]]!=null));if(!dost.includes(AN.st)){AN.st=dost[0];AN.lin=null}
if(AN.lin==null)anDomLinia(m);const i=AN_ST[AN.st][1];
const A=anKarta(m.h,m.lab.hh,i),B=anKarta(m.g,m.lab.ha,i),n=A.n+B.n,tr=A.tr+B.tr,pr=n?tr/n:0,ocena=pr>=.7?"MOCNA LINIA":pr>=.5?"ŚREDNIA LINIA":"SŁABA LINIA";
const sr2=sr([A.avg,B.avg].filter(x=>x!=null));
return`<div class="tdhead"><h2>Statystyki zespołów</h2><p class="m">Wybierz mecz, statystykę i linię &mdash; zobaczysz, jak często była pokryta.</p></div>
<div class="anbox" data-zb="wybor"><div class="zbh">${zbBtn("wybor",`Wybór: ${m.h} &ndash; ${m.g}, ${AN_ST[AN.st][0].toLowerCase()} ${AN.kier===">"?"powyżej":"poniżej"} ${AN.lin.toFixed(1)}`)}</div><div class="anlab">Mecz</div><div class="seg">${ligi.map(l=>`<button class="${l===AN.liga?"on":""}" data-an="liga" data-v="${l}">${l}</button>`).join("")}</div>
<div class="anmecze">${ML.map(x=>`<button class="anm${mk_(x)===AN.mk?" on":""}" data-an="mk" data-v="${mk_(x)}"><small>${dzienTxt(x.data)}, ${x.godz}</small><b>${x.h}</b><b>${x.g}</b></button>`).join("")}</div>
<div class="anlab">Statystyka</div><div class="seg">${dost.map(k=>`<button class="${k===AN.st?"on":""}" data-an="st" data-v="${k}">${AN_ST[k][0]}</button>`).join("")}</div>
<div class="seg male">${[["mecz","W meczu"],["wl",AN_ST[AN.st][2]],["ryw",AN_ST[AN.st][3]]].map(([v,n])=>`<button class="${AN.tryb===v?"on":""}" data-an="tryb" data-v="${v}">${n}</button>`).join("")}</div>
<div class="anlab">Linia</div><div class="anrow"><div class="seg male" style="margin:0">${[[">","Powyżej"],["<","Poniżej"]].map(([v,n])=>`<button class="${AN.kier===v?"on":""}" data-an="kier" data-v="${v}">${n}</button>`).join("")}</div>
<div class="linia" style="margin:0"><button data-an="minus" aria-label="Zmniejsz linię">&minus;</button><span>${AN.lin.toFixed(1)}</span><button data-an="plus" aria-label="Zwiększ linię">+</button></div>
<div class="seg male" style="margin:0">${[5,10,20].map(v=>`<button class="${AN.n===v?"on":""}" data-an="n" data-v="${v}">ost. ${v}</button>`).join("")}</div></div></div>
<h3 class="antyt">${m.h} &ndash; ${m.g}</h3>
<div class="angrid">${A.html}<div class="anmid"><small>${AN_ST[AN.st][0].toUpperCase()}: ${AN.tryb==="mecz"?"W MECZU":(AN.tryb==="wl"?AN_ST[AN.st][2]:AN_ST[AN.st][3]).toUpperCase()}</small>
<div class="ankolo" style="--p:${pr*100}"><b>${Math.round(pr*100)}%</b><span>obu drużyn</span></div>
<p>Linia ${AN.kier===">"?"powyżej":"poniżej"} ${AN.lin.toFixed(1)} weszła w <b>${tr} z ${n}</b> meczów</p><p class="m">${m.h} ${A.tr}/${A.n}, ${m.g} ${B.tr}/${B.n}</p>
<div class="anmid-st"><div><b>${fmt1(sr2)}</b><small>średnia w ich meczach</small></div><div><b>${tr}/${n}</b><small>meczów z linią</small></div></div><span class="anocena">${ocena}</span></div>${B.html}</div>`}
// ================= ZAKŁADY SPECJALNE (symulacja sezonu) =================
let SPL="";
function specHTML(){const K=Object.keys(SPEC);if(!K.length)return'<p class="m">Brak danych do symulacji sezonu.</p>';if(!SPEC[SPL])SPL=K[0];const S=SPEC[SPL];
const top=(c,n)=>S.tab.slice().sort((a,b)=>b[c]-a[c]).slice(0,n).filter(r=>r[c]>0);
const box=(tyt,c,kl)=>`<div class="spbox ${kl}"><div class="spbox-t">${tyt}</div>${top(c,3).map(r=>`<div class="spr"><span class="spr-n">${r[0]}</span><span class="spr-b"><i style="width:${r[c]}%"></i></span><b>${fmt1(r[c])}%</b><small>${(100/r[c]).toFixed(2)}</small></div>`).join("")||'<p class="m">&ndash;</p>'}</div>`;
const pc=(v,kl)=>v?`<td class="pc ${kl}"><span style="--w:${Math.min(100,v)}%">${fmt1(v)}%</span></td>`:'<td class="pc0">&ndash;</td>';
return`<div class="tdhead"><h2>Zakłady specjalne</h2><p class="m">Mistrz, top 4 i spadek: ${S.sym.toLocaleString("pl")} symulacji pozostałych ${S.pozostalo} meczów sezonu modelem Poissona.</p></div>
<div class="seg">${K.map(k=>`<button class="${k===SPL?"on":""}" data-spl="${k}">${SPEC[k].liga}</button>`).join("")}</div>
<div class="spgrid">${box("&#x1F3C6; Mistrz",5,"g")}${box("&#x2B50; Top 4",6,"b")}${box(`&#x2B07;&#xFE0F; Spadek (${S.spadek} ${S.spadek===1?"miejsce":"miejsca"})`,7,"r")}</div>
<p class="m" style="margin:0 0 8px">Mała liczba po prawej to uczciwy kurs (bez marży bukmachera).</p>
<div data-zb="tabela"><div class="zbh">${zbBtn("tabela","Pełna tabela")}</div><div class="spwrap"><table class="sptab"><thead><tr><th>Drużyna</th><th>M</th><th>Pkt</th><th>+/-</th><th>Pkt na koniec</th><th>Mistrz</th><th>Top 4</th><th>Spadek</th></tr></thead><tbody>
${S.tab.map((r,j)=>`<tr class="${j>=S.tab.length-S.spadek?"spz":j<4?"spt":""}"><td><span class="spm">${j+1}</span>${r[0]}</td><td>${r[2]}</td><td><b>${r[1]}</b></td><td>${r[3]>0?"+":""}${r[3]}</td><td>${fmt1(r[4])}</td>
${pc(r[5],"g")}${pc(r[6],"b")}${pc(r[7],"r")}</tr>`).join("")}</tbody></table></div></div>`}
// ================= SERIE ZAWODNIKÓW =================
const SER_ST={sh:["Strzały",5],sot:["Celne",6],fc:["Faule",8],fs:["Wywalczone",9],tk:["Odbiory",11],gol:["Gole",3],as:["Asysty",4]};
const SER={st:"sh",od:6};let ZSUB="typy";
// najlepsze serie od 3 (np. 3+ strzały, 3+ odbiory) - u góry zakładki Zawodnicy
const TOP3_ST={sh:["Strzały",5],tk:["Odbiory",11],fc:["Faule",8],fs:["Wywalczone",9]};let TOP3="sh";
// zawodnicy, którzy raczej nie zagrają (kontuzja albo 2+ opuszczone mecze)
const nieGra=(m,s,imie)=>((m.lab&&m.lab.kont&&m.lab.kont[s])||[]).some(z=>z[2]&&z[0]===imie);
function kontHTML(m){const Q=m.lab&&m.lab.kont;if(!Q||!(Q.H||Q.A))return"";
return`<div class="kont"><b>&#x1F691; Nieobecni i niepewni</b>${["H","A"].map(s=>(Q[s]||[]).length?`<div><span>${s==="H"?m.h:m.g}</span>${Q[s].map(z=>`<p class="${z[2]?"out":""}">${esc(z[0])} <small>${esc(z[1])}</small></p>`).join("")}</div>`:"").join("")}</div>`}
function top3Lista(){const [,i]=TOP3_ST[TOP3],out=[];
D.forEach(m=>{const Z=m.lab&&m.lab.zaw;if(!Z)return;if(DZIEN&&m.data!==DZIEN)return;if(liga.value&&m.liga!==liga.value)return;
["H","A"].forEach(s_=>(Z[s_]||[]).forEach(([imie,rows])=>{if(nieGra(m,s_,imie))return;const v=rows.slice(0,10).map(r=>r[i]),z=v.filter(x=>x!=null);if(z.length<6)return;
let best=null;for(let pr=3;pr<=8;pr++){const tr=z.filter(x=>x>=pr).length;if(tr/z.length>=.6)best=[pr,tr]}   // najwyższa linia z serią
if(!best)return;out.push({imie,druz:s_==="H"?m.h:m.g,m,v,pr:best[0],tr:best[1],n:z.length,sr:sr(z)})}))});
return out.sort((a,b)=>b.pr-a.pr||b.tr/b.n-a.tr/a.n||b.sr-a.sr).slice(0,10)}
function top3HTML(){const L=top3Lista();
return`<section class="top3" data-zb="top3"><div class="top3-h zbh"><h3>${zbBtn("top3","&#x1F525; Najlepsze serie od 3+")}</h3><div class="seg male" style="margin:0">${Object.entries(TOP3_ST).map(([k,[n]])=>`<button class="${k===TOP3?"on":""}" data-top3="${k}">${n}</button>`).join("")}</div></div>
${L.length?`<div class="top3-l">${L.map((z,j)=>`<div class="top3-w"><span class="top3-n">${j+1}</span><div class="ser-n"><b>${z.imie}</b><small>${z.druz} &middot; ${z.m.h} &ndash; ${z.m.g}, ${dzienTxt(z.m.data)} ${z.m.godz}</small></div>
<div class="ser-k">${z.v.map(x=>x==null?'<i class="b">&nbsp;</i>':`<i class="${x>=z.pr?"t":""}">${x}</i>`).join("")}</div><div class="ser-w"><span class="top3-pr">${z.pr}+</span><b>${z.tr}/${z.n}</b><small>${TOP3_ST[TOP3][0].toLowerCase()}</small></div></div>`).join("")}</div>`
:`<p class="m">Brak zawodników z co najmniej 6 na 10 meczów z wynikiem 3+ w tej statystyce.</p>`}</section>`}
function serieLista(){const out=[],[,i]=SER_ST[SER.st];
D.forEach(m=>{const Z=m.lab&&m.lab.zaw;if(!Z)return;if(DZIEN&&m.data!==DZIEN)return;if(liga.value&&m.liga!==liga.value)return;
const gr=[];["H","A"].forEach(s=>(Z[s]||[]).forEach(([imie,rows])=>{if(nieGra(m,s,imie))return;const v=rows.slice(0,10).map(r=>r[i]);const z=v.filter(x=>x!=null);if(z.length<6)return;
let best=null;for(const L of [0.5,1.5,2.5,3.5,4.5,5.5]){const tr=z.filter(x=>x>L).length;if(tr/z.length>=SER.od/10)best=[L,tr]}
if(best)gr.push({imie,druz:s==="H"?m.h:m.g,L:best[0],tr:best[1],n:z.length,v})}));
gr.sort((a,b)=>b.L-a.L||b.tr/b.n-a.tr/a.n);if(gr.length)out.push([m,gr])});return out}
function serieHTML(){const L=serieLista(),n=L.reduce((s,[,g])=>s+g.length,0);
return`<div class="tdhead"><h2>Serie zawodników</h2><p class="m">Zawodnicy, którzy w co najmniej ${SER.od} z 10 ostatnich meczów przekroczyli swoją linię. ${n} ${n===1?"zawodnik":"zawodników"}.</p></div>
<div class="seg">${Object.entries(SER_ST).map(([k,[nz]])=>`<button class="${k===SER.st?"on":""}" data-ser="st" data-v="${k}">${nz}</button>`).join("")}</div>
<div class="anrow"><span class="m">Seria od</span><div class="seg male" style="margin:0">${[6,7,8,9,10].map(v=>`<button class="${SER.od===v?"on":""}" data-ser="od" data-v="${v}">${v}/10</button>`).join("")}</div></div>
${L.map(([m,gr])=>`<div class="tdk" data-zb="s|${mkey(m)}"><div class="tdtop zbh"><span class="m">${m.liga} &middot; ${dzienTxt(m.data)}, ${m.godz} &middot; ${gr.length} ${odm(gr.length,"zawodnik","zawodników","zawodników")}</span>${zbBtn("s|"+mkey(m),"")}</div><div class="tdmecz zbh">${m.h} &ndash; ${m.g}</div>
${gr.map(z=>`<div class="serw"><div class="ser-n"><b>${z.imie}</b><small>${z.druz}</small></div><div class="ser-t"><small>${SER_ST[SER.st][0].toUpperCase()}</small><b>Powyżej ${z.L}</b></div>
<div class="ser-k">${z.v.map(x=>x==null?'<i class="b">&nbsp;</i>':`<i class="${x>z.L?"t":""}">${x}</i>`).join("")}</div><div class="ser-w"><b>${z.tr}/${z.n}</b><small>meczów</small></div></div>`).join("")}</div>`).join("")||'<p class="m">Brak zawodników z taką serią. Obniż próg serii.</p>'}`}
document.addEventListener("click",e=>{
const a=e.target.closest("[data-tdk]");if(a){TDK=a.dataset.tdk;td.innerHTML=tdHTML();return}
const b=e.target.closest("[data-an]");if(b){const t=b.dataset.an,v=b.dataset.v;
if(t==="liga"){AN.liga=v;AN.mk="";AN.lin=null}else if(t==="mk"){AN.mk=v;AN.lin=null}else if(t==="st"){AN.st=v;AN.lin=null}else if(t==="tryb"){AN.tryb=v;AN.lin=null}
else if(t==="kier")AN.kier=v;else if(t==="n"){AN.n=+v;AN.lin=null}else if(t==="minus")AN.lin=Math.max(.5,AN.lin-1);else if(t==="plus")AN.lin+=1;an.innerHTML=anHTML();return}
const c=e.target.closest("[data-spl]");if(c){SPL=c.dataset.spl;spec.innerHTML=specHTML();return}
const d=e.target.closest("[data-ser]");if(d){SER[d.dataset.ser]=d.dataset.ser==="od"?+d.dataset.v:d.dataset.v;rys();return}
const z=e.target.closest("[data-zsub]");if(z){ZSUB=z.dataset.zsub;rys();return}
const t3=e.target.closest("[data-top3]");if(t3){TOP3=t3.dataset.top3;const el=document.querySelector(".top3");if(el)el.outerHTML=top3HTML();return}});
const STAN=__STAN__;
const RK_N={wynik:"Wynik",bramki:"Bramki",rozne:"Rożne",kartki:"Kartki",strzaly:"Strzały",faule:"Faule",zaw:"Zawodnicy",inne:"Inne"};
function nauHTML(N){if(!N||!N.dziennik||!N.dziennik.length)return'<p class="m">Pierwsza nauka odbędzie się przy najbliższym odświeżeniu.</p>';
const nast=(()=>{const d=new Date(N.data);d.setDate(d.getDate()+7);return d.toLocaleDateString("pl")})();
return`<p class="m">Raz w tygodniu program porównuje obiecane procenty z tym, co naprawdę weszło, i poprawia rynki, które się myliły. Poprawka wchodzi tylko, gdy sprawdza się na najnowszych typach. Następna nauka: ${nast}.</p>
${N.dziennik.slice(0,4).map(w=>`<div class="naud"><b>${w.data}</b><table class="nautab"><tr><th>Rynek</th><th>Typów</th><th>Obiecane</th><th>Weszło</th><th>Zmiana</th></tr>
${w.zmiany.map(z=>`<tr><td>${RK_N[z.rk]||(z.rk.startsWith("zaw: ")?"&#x1F464; "+z.rk.slice(5):z.rk)}</td><td>${z.n}</td><td>${z.obiec!=null?z.obiec+"%":"&ndash;"}</td><td>${z.weszlo!=null?z.weszlo+"%":"&ndash;"}</td>
<td class="${z.decyzja==="poprawka"?(z.przes<0?"nm":"np"):""}">${z.decyzja==="poprawka"?(z.przes>0?"+":"")+z.przes+" pkt":z.decyzja}</td></tr>`).join("")}</table></div>`).join("")}`}
// zakładki
// wejście strony: karty wjeżdżają po kolei, liczby w nagłówku odliczają się od zera
(()=>{if(matchMedia("(prefers-reduced-motion: reduce)").matches)return;document.body.classList.add("intro");
setTimeout(()=>document.body.classList.remove("intro"),1500);
kpi.querySelectorAll("b").forEach(b=>{const m=/^([0-9]+)([/]([0-9]+))?$/.exec(b.textContent.trim());if(!m)return;
const a=+m[1],c=m[3]?+m[3]:null,t0=performance.now();
const krok=n=>{const q=Math.min(1,(n-t0)/800),e=1-Math.pow(1-q,3);b.textContent=Math.round(a*e)+(c!=null?"/"+Math.round(c*e):"");if(q<1)requestAnimationFrame(krok)};
requestAnimationFrame(krok)})})();
// ================= MOJE KUPONY =================
// Kupony są tylko w tej przeglądarce (localStorage) - nic nie jest wysyłane.
let MKP=[];try{MKP=JSON.parse(localStorage.getItem("mojeKupony")||"[]")}catch(e){}
let MKD=null,MKW=null,MKI="";        // MKD = odczytany kupon do sprawdzenia, MKW = wyniki meczów
const mkZap=()=>{try{localStorage.setItem("mojeKupony",JSON.stringify(MKP))}catch(e){MKI="Nie udało się zapisać w tej przeglądarce."}};
const nrm=t=>String(t).toLowerCase().replace(/ł/g,"l").replace(/ø/g,"o").normalize("NFD").replace(/[\\u0300-\\u036f]/g,"").replace(/[^a-z0-9.+ ]/g," ").replace(/\\s+/g," ").trim();
const MKA={"manchester city":"man city","manchester united":"man united","manchester utd":"man united","nottingham forest":"nott m forest","nottingham":"nott m forest","wolverhampton":"wolves","wolverhampton wanderers":"wolves",
"bayern monachium":"bayern munich","bayern":"bayern munich","sporting":"sp lisbon","sporting cp":"sp lisbon","sporting lizbona":"sp lisbon","sporting lisbon":"sp lisbon","sporting braga":"sp braga","sc braga":"sp braga","braga":"sp braga",
"vitoria guimaraes":"guimaraes","benfica lizbona":"benfica","fc porto":"porto","atletico madryt":"ath madrid","atletico madrid":"ath madrid","real madryt":"real madrid","athletic bilbao":"ath bilbao","athletic club":"ath bilbao",
"inter mediolan":"inter","inter milan":"inter","ac milan":"milan","real sociedad":"sociedad","real betis":"betis","betis sewilla":"betis","sevilla fc":"sevilla","rayo vallecano":"vallecano","espanyol":"espanol","espanyol barcelona":"espanol","celta vigo":"celta","deportivo alaves":"alaves",
"borussia dortmund":"dortmund","borussia monchengladbach":"m gladbach","borussia m gladbach":"m gladbach","bayer leverkusen":"leverkusen","eintracht frankfurt":"ein frankfurt","eintracht":"ein frankfurt","1. fc koln":"fc koln","fc koln":"fc koln","fsv mainz":"mainz","rb lipsk":"rb leipzig","sankt pauli":"st pauli","hamburger sv":"hamburg",
"psg":"paris sg","paris saint germain":"paris sg","paris saint germain fc":"paris sg","olympique marsylia":"marseille","olympique marseille":"marseille","olympique lyon":"lyon","olympique lyonnais":"lyon","as monaco":"monaco","stade rennes":"rennes","saint etienne":"st etienne",
"as roma":"roma","juventus turyn":"juventus","ssc napoli":"napoli","atalanta bergamo":"atalanta","hellas verona":"verona","psv":"psv eindhoven","ajax amsterdam":"ajax","feyenoord rotterdam":"feyenoord",
"sheffield wednesday":"sheffield weds","queens park rangers":"qpr","west bromwich albion":"west brom","west bromwich":"west brom","leeds united":"leeds","newcastle united":"newcastle","west ham united":"west ham","tottenham hotspur":"tottenham","brighton hove albion":"brighton"};
const mkN=t=>{const a=nrm(t).replace(/\\./g," ").replace(/\\s+/g," ").trim();const b=MKA[nrm(t)]||MKA[a]||a;return b.replace(/\\b(fc|cf|sc|afc|bk|fk|sk|kv|ssc|rcd|cd|ud|club)\\b/g," ").replace(/\\s+/g," ").trim()||b};
const mkOdl=(a,b)=>{if(a===b)return 0;if(Math.abs(a.length-b.length)>2)return 9;let p=[...Array(b.length+1).keys()];for(let i=1;i<=a.length;i++){const q=[i];for(let j=1;j<=b.length;j++)q[j]=Math.min(p[j]+1,q[j-1]+1,p[j-1]+(a[i-1]!==b[j-1]));p=q}return p[b.length]};
const MKO=new Set(["real","city","united","sporting","athletic","saint","racing","deportivo","dinamo","dynamo","union","sp","st"]);
function mkSim(a,b){a=mkN(a);b=mkN(b);if(!a||!b)return 0;if(a===b)return 1;const A=a.split(" "),B=b.split(" ");let n=0,moc=false;
for(const x of A){const y=B.find(y=>x===y||(x.length>3&&y.length>3&&(x.startsWith(y)||y.startsWith(x)))||(x.length>4&&y.length>4&&mkOdl(x,y)<=1));if(y){n++;if(!MKO.has(x)&&x.length>2)moc=true}}
return moc?n/Math.max(A.length,B.length)*.5+n/Math.min(A.length,B.length)*.45:0}
const mkDz=d=>{const [a,b,c]=d.split("/").map(Number);return new Date(c,b-1,a).getTime()};
function mkMecz(h,g,lista,od,doo){let best=null,bs=0;for(const m of lista){const t=mkDz(m.data||m.d);if(od!=null&&(t<od||t>doo))continue;
const s1=mkSim(h,m.h),s2=mkSim(g,m.g);if(s1<.45||s2<.45)continue;if(s1+s2>bs+.001){bs=s1+s2;best=m}}return best}
// ---- rozpoznawanie typu: ten sam zapis co w programie (np. ["rozne",">",9.5], ["dr","kartki","<",1.5,"H"], ["zaw","Jan K","sh",2,"H"])
const MK_CO=[["zle",/spalon|aut(y|ow)\\b|posiadani|rzuty karne|rzut karny|parad|podan/],["celne",/celn|sot\\b/],["strzaly",/strzal(y|ow|u)?\\b|uderze/],["rozne",/rozn/],["kartki",/kart(ek|ki|ka)|zolt/],["faule",/faul/],["gole",/gol|bram/]];
const MK_NAZ={gole:"gole",rozne:"rożne",kartki:"kartki",strzaly:"strzały",celne:"strzały celne",faule:"faule"};
const MK_ZN={gol:"gole",as:"asysty",sh:"strzały",sot:"strzały celne",kar:"kartka",fc:"faule",fs:"faulowany",tk:"odbiory"},MK_ZI=["gol","as","sh","sot","kar","fc","fs","tk"];
// słowa, które mogą być w opisie typu; każde inne (np. nazwisko spoza listy) = nie zgadujemy
const MK_SL=/^(liczb|sum[ay]|laczn|razem|ogol|mecz|spotkan|rzut|rozn|gol|bram|strzal|strzel|celn|kart|zolt|czerw|faul|powyz|poniz|ponad|over|under|pow|pon|gospod|gosc|druzyn|zespol|wynik|koncow|rezult|zwyci|wygra|remis|podwoj|szans|lub|tak|nie|obie|obyd|oba|btts|total|regul|czas|min|najmniej|przynajm|wiecej|mniej|niz|przez|oddan|wykon|zdob|lini|typ|both|team|score|match|result|goal|corner|card|shot|full|time|zdarz|bez|swiatl|popeln|otrzym|rynek|zaklad|the)/;
const mkObce=(t0,h,g)=>{const T=new Set([h,g].flatMap(n=>[nrm(n),mkN(n),...Object.keys(MKA).filter(k=>MKA[k]===mkN(n))]).flatMap(x=>x.split(" ")));
return t0.replace(/\\./g," ").split(/ +/).filter(x=>/^[a-z]{3,}$/.test(x)&&!MK_SL.test(x)&&!T.has(x)&&![...T].some(y=>y.length>3&&(x.startsWith(y)||y.startsWith(x)&&x.length>3||x.length>4&&mkOdl(x,y)<=1)))};
const MK_ZS=/^(strzelec|zawodnik|gracz|asyst|odbio|wslizg|odbiory|faulowan|sfaul|wywalcz|kart|zobaczy|dostanie|sot|tackle|kiedykolwiek|anytime)/;
function mkTyp(tekst,h,g,gracze){const t0=nrm(String(tekst).replace(/(\\d),(\\d)/g,"$1.$2"));if(!t0)return null;
if(/polow|przerw|handicap|hcp|dokladn|pierwsz|ostatni|minut|1\\. ?pol|2\\. ?pol|kwarta|awans|parzyst|bez remisu|wygra do zera|zwrot|draw no bet|najwiecej|wiecej (rozn|kart|strzal)/.test(t0))return null;
let op=null,lin=null,m;
if(m=/(powyzej|ponad|over|wiecej niz|\\bpow\\.?|\\+)\\s*\\(?(\\d+(?:\\.\\d+)?)/.exec(t0)){op=">";lin=+m[2]}
else if(m=/(ponizej|under|mniej niz|\\bpon\\.?)\\s*\\(?(\\d+(?:\\.\\d+)?)/.exec(t0)){op="<";lin=+m[2]}
else if(m=/(?:co najmniej|minimum|min\\.?)\\s*(\\d+)\\b/.exec(t0)||/\\b(\\d+)\\s*\\+/.exec(t0)||/\\b(\\d+) lub wiecej/.exec(t0)){op=">";lin=+m[1]-.5}
const sl=new Set(t0.replace(/\\./g," ").split(" "));const kand=(gracze||[]).map(x=>{const N=nrm(x[0]).replace(/\\./g," ").trim().split(/ +/),z=N[N.length-1];
if(z.length<4||!sl.has(z)||mkN(h).split(" ").includes(z)||mkN(g).split(" ").includes(z))return null;return[N.filter(q=>sl.has(q)||[...sl].some(w=>w.length===1&&q[0]===w)).length,x]}).filter(Boolean).sort((a,b)=>b[0]-a[0]);
if(kand.length>1&&kand[0][0]===kand[1][0])return null;const imie=kand.length?kand[0][1]:null;
{const zn=imie?new Set(nrm(imie[0]).replace(/\\./g," ").split(" ")):new Set();const ob=mkObce(t0,h,g).filter(x=>!zn.has(x)&&!(imie&&MK_ZS.test(x)));if(ob.length)return null}
if(imie){let co=/faulowan|wywalcz|na nim|sfaulowan/.test(t0)?"fs":/faul/.test(t0)?"fc":/asyst/.test(t0)?"as":/odbio|wslizg|tackle/.test(t0)?"tk":/kart|zolt/.test(t0)?"kar":/celn/.test(t0)?"sot":/strzeli|strzelec|gol|bram/.test(t0)?"gol":/strzal/.test(t0)?"sh":null;
if(!co||op==="<")return null;const prog=lin==null?1:Math.floor(lin)+1;if(lin==null&&(co==="sh"||co==="tk"||co==="fc"||co==="fs"))return null;return["zaw",imie[0],co,prog,imie[1]]}
const bez=n=>{if(Object.keys(MKA).some(k=>MKA[k]===mkN(n)&&(" "+t0+" ").includes(" "+k+" ")))return true;const N=mkN(n).split(" ").concat(nrm(n).split(" ")).filter(x=>x.length>2&&!MKO.has(x));return N.some(x=>new RegExp("\\\\b"+x.replace(/[.+]/g,"\\\\$&")+"\\\\b").test(t0))||t0.includes(mkN(n))};
const jh=bez(h),jg=bez(g);
if(/obie|btts|oba zespoly|obydwie/.test(t0)&&/strzel|gol|bram|btts/.test(t0)&&op==null)return["btts",!/\\bnie\\b|\\bno\\b/.test(t0)];
if(op&&(/wygra|zwyci|remis|\\bobie\\b|\\b(1x|x2|12)\\b/.test(t0)||(t0.match(/powyzej|ponizej|over|under/g)||[]).length>1))return null;   // typ łączony - rozliczasz ręcznie
if(op){const co=(MK_CO.find(([,r])=>r.test(t0))||["gole"])[0];if(co==="zle")return null;const str=jh&&!jg?"H":jg&&!jh?"A":/gospodarz|druzyna 1|zespol 1/.test(t0)?"H":/\\bgosc|druzyna 2|zespol 2/.test(t0)?"A":null;
return str?["dr",co,op,lin,str]:[co,op,lin]}
const r=t0.replace(/1\\s?x\\s?2/g," ").replace(/[().]/g," ").replace(/\\s+/g," ").trim(),lub=/\\blub\\b|\\bor\\b|podwojna/.test(r);
if(/\\b1x\\b/.test(r))return["res","WD"];if(/\\bx2\\b/.test(r))return["res","DL"];if(/\\b12\\b/.test(r))return["res","WL"];
if(lub){if(/remis|\\bx\\b/.test(r)&&jh!==jg)return["res",jh?"WD":"DL"];if(jh&&jg)return["res","WL"];return null}
if(/remis|\\bx\\b/.test(r)&&!jh&&!jg)return["res","D"];if(/\\b1\\b|gospodarz/.test(r)&&!jg)return["res","W"];if(/\\b2\\b|\\bgosc/.test(r)&&!jh)return["res","L"];
if(jh!==jg&&(/wygra|zwyci|wynik|rezultat|koncow/.test(r)||mkSim(tekst,jh?h:g)>=.8))return["res",jh?"W":"L"];return null}
const mkOpis=(sp,h,g)=>{if(!sp)return"";const L=(o,l)=>(o===">"?"powyżej ":"poniżej ")+l;
if(sp[0]==="res")return({W:"wygra "+h,D:"remis",L:"wygra "+g,WD:h+" lub remis",DL:g+" lub remis",WL:"bez remisu"})[sp[1]];if(sp[0]==="btts")return"obie strzelą: "+(sp[1]?"tak":"nie");
if(sp[0]==="zaw")return`${sp[1]}: ${MK_ZN[sp[2]]} ${sp[3]}+`;if(sp[0]==="dr")return`${sp[4]==="H"?h:g}: ${MK_NAZ[sp[1]]} ${L(sp[2],sp[3])}`;return`${MK_NAZ[sp[0]]} w meczu ${L(sp[1],sp[2])}`};
// ---- wynik jednego zdarzenia: true / false / "z" (zwrot) / null (brak danych)
const MK_K={rozne:0,strzaly:6,celne:8,faule:10};
function mkWyn(sp,r){if(!sp||!r)return null;const [a,b]=r.w.split(":").map(Number),S=r.s||[];const st=co=>{if(co==="gole")return[a,b];if(co==="kartki")return S[2]==null?null:[S[2]+(S[4]||0),S[3]+(S[5]||0)];const i=MK_K[co];return S[i]==null||S[i+1]==null?null:[S[i],S[i+1]]};
const por=(v,o,l)=>v===l?"z":o===">"?v>l:v<l;
if(sp[0]==="res")return sp[1].includes(a>b?"W":a===b?"D":"L");if(sp[0]==="btts")return(a>0&&b>0)===sp[1];
if(sp[0]==="zaw"){if(!r.z)return null;const z=r.z[sp[1]];if(!z)return"z";const v=z[MK_ZI.indexOf(sp[2])];return v==null?null:v>=sp[3]}
if(sp[0]==="dr"){const v=st(sp[1]);return v?por(v[sp[4]==="H"?0:1],sp[2],sp[3]):null}const v=st(sp[0]);return v?por(v[0]+v[1],sp[1],sp[2]):null}
// ---- odczyt wklejonego tekstu
const mkL=t=>+String(t).replace(/\\s/g,"").replace(",",".");
const MK_SM=/^(kupon|zaklad|zdarze|numer|nr |id\\b|data|godzina|status|w grze|w toku|otwart|aktywn|przyjet|wygrana|do wygrania|ewentualn|mozliwa|potencjaln|podatek|bonus|akumul|solo|ako|system|cash|udostepnij|kopiuj|szczegol|pilka nozna|superbet|sts|fortuna|betclic|betfan|lvbet|fuksiarz|zamknij|pokaz|suma|razem|live|dzis|jutro)\\b/;
function mkCzyt(tekst){let st=null,ku=null,wy=null;
let L=tekst.replace(/\\r/g,"").replace(/[–—−]/g,"-").replace(/[|•·]/g," ").split("\\n").map(x=>x.trim()).filter(Boolean);
const liczba=/(\\d{1,3}(?:[ \\u00a0]\\d{3})*(?:[.,]\\d{1,2})?|\\d+(?:[.,]\\d{1,2})?)/;const wez=(i,re)=>{const n=nrm(L[i]).replace(/\\s+/g," ");if(!re.test(n))return null;const po=L[i].replace(/^[^\\d]*/,"");let m=liczba.exec(po);if(m)return mkL(m[1]);m=L[i+1]&&/^[^\\d]{0,3}\\d/.test(L[i+1])?liczba.exec(L[i+1]):null;if(m){L[i+1]="";return mkL(m[1])}return null};
for(let i=0;i<L.length;i++){let v;if(st==null&&(v=wez(i,/\\bstawka|\\bwklad|postawion/))!=null){st=v;L[i]="";continue}
if((v=wez(i,/kurs (laczny|calkowity|ako|kuponu|koncowy)|(laczny|calkowity|ako) kurs/))!=null){ku=v;L[i]="";continue}
if((v=wez(i,/wygran|do wyplaty/))!=null&&!/wygrana (?!.*(pln|zl|\\d))/.test(nrm(L[i]))){wy=v;L[i]="";continue}}
L=L.filter(Boolean);
// data i godzina -> osobno, żeby 22.12 nie udawało kursu
const DR=/\\b(\\d{1,2})[./](\\d{1,2})(?:[./](\\d{2,4}))?(?=[\\s,]*(?:\\d{1,2}:\\d{2}|$|r\\b|godz))|\\b(\\d{1,2})[./](\\d{1,2})[./](\\d{2,4})\\b/;
const W=L.map(x=>{let data=null;const m=DR.exec(x);if(m){const d=+(m[1]||m[4]),mo=+(m[2]||m[5]);if(d<=31&&mo<=12&&mo>0&&(/\\d{1,2}:\\d{2}/.test(x)||m[3]||m[6]))data=[d,mo]}
let y=data?x.replace(DR," "):x;y=y.replace(/\\b\\d{1,2}:\\d{2}\\b/g," ").replace(/\\b(dzi[sś]|jutro|wczoraj|pon|wt|[sś]r|czw|pt|sob|nd|niedz)\\b\\.?,?/gi," ").replace(/\\s+/g," ").replace(/^[\\s,.;:-]+|[\\s,;:-]+$/g,"").trim();return{x:y,data}});
const para=y=>{const m=/^(.{2,40}?)\\s+(?:-|vs\\.?|v)\\s+(.{2,60})$/i.exec(y);if(!m||!/[a-ząćęłńóśźż]{3}/i.test(m[1])||!/[a-ząćęłńóśźż]{3}/i.test(m[2]))return null;
if([m[1],m[2]].some(x=>/\\b(powyzej|ponizej|over|under|wynik|liczba|suma|polowa|gole|goli|bramki|bramek|rozne|roznych|kartki|kartek|strzaly|strzalow|faule|fauli|obie|handicap|podwojna|remis)\\b/.test(nrm(x.split(/:\\s|\\s{2,}/)[0]))))return null;return[m[1].replace(/^\\d+[.)]\\s*/,"").trim(),m[2].trim()]};
const PO=[];for(let i=0;i<W.length;i++){let p=para(W[i].x),reszta="",dl=1;if(p){const q=/^(.*?)(?::\\s+|\\s{2,})(.+)$/.exec(p[1]);if(q){p[1]=q[1].trim();reszta=q[2]}else{const k=/^(.*?)\\s+@?\\s*(\\d{1,3}[.,]\\d{2})$/.exec(p[1]);if(k){p[1]=k[1];reszta=k[2]}}}
else if(W[i+1]){const m=D.find(m=>mkSim(W[i].x,m.h)>=.8&&mkSim(W[i+1].x,m.g)>=.8);if(m){p=[W[i].x,W[i+1].x];dl=2}}
if(p){PO.push({i,dl,h:p[0],g:p[1],reszta,data:W[i].data});i+=dl-1}}
const ist=o=>o.x&&!MK_SM.test(nrm(o.x))&&!/^[\\d\\s.,:%zł-]+$/i.test(o.x);
const przed=PO.length?W.slice(0,PO[0].i).some(ist):false,ost=PO[PO.length-1],poO=ost?W.slice(ost.i+ost.dl).some(ist)||!!ost.reszta:false;const najpierwTyp=przed&&!poO;
const kursPod=i=>{let n=0;while(W[i+n]&&/^(?:kurs:?)?\\s*\\d{1,3}[.,]\\d{2}$/i.test(W[i+n].x))n++;return n};
const legs=[];PO.forEach((m,j)=>{const kon=m.i+m.dl,a=najpierwTyp?(j?PO[j-1].i+PO[j-1].dl+kursPod(PO[j-1].i+PO[j-1].dl):0):m.i+m.dl,b=najpierwTyp?m.i:(PO[j+1]?PO[j+1].i:W.length);
const cz=W.slice(a,b);if(najpierwTyp)cz.push(...W.slice(kon,kon+kursPod(kon)));if(m.reszta)cz.unshift({x:m.reszta});let data=m.data;const kursy=[],op=[];
cz.forEach(o=>{if(o.data&&!data)data=o.data;let y=o.x.replace(/(?:@|\\bkurs\\b:?)\\s*(\\d{1,3}[.,]\\d{1,3})/i,(q,k)=>{kursy.push(mkL(k));return" "});
y=y.replace(/(^|\\s)(\\d{1,3}[.,]\\d{2})(?=\\s|$)/g,(q,s,k,poz)=>{if(/(powy|poni|over|under|ponad|ni[zż]|\\+|pow\\.|pon\\.)[^\\d]*$/i.test(y.slice(0,poz+s.length)))return q;kursy.push(mkL(k));return" "}).replace(/\\s+/g," ").replace(/[@:;,-]+\\s*$/,"").trim();
if(y&&!MK_SM.test(nrm(y))&&(/^(1|2|12)$/.test(y)||!/^[\\d\\s.,:%-]+$/.test(y)))op.push(y)});
const dn=mkMecz(m.h,m.g,D);const gr=dn?mkGracze(dn):[];const h=dn?dn.h:m.h,g=dn?dn.g:m.g;
const pojed=op.filter(o=>mkTyp(o,h,g,gr));let grupy=[op.join(" · ")];
if(pojed.length>1){grupy=[];let buf=[];op.forEach(o=>{buf.push(o);if(mkTyp(o,h,g,gr)){grupy.push(buf.join(" · "));buf=[]}});if(buf.length&&grupy.length)grupy[grupy.length-1]+=" · "+buf.join(" · ")}
else if(op.length>1&&kursy.length===op.length)grupy=op.slice();
const r=new Date();let dat=dn?dn.data:data?`${String(data[0]).padStart(2,"0")}/${String(data[1]).padStart(2,"0")}/${r.getFullYear()+(data[1]<r.getMonth()-5?1:data[1]>r.getMonth()+7?-1:0)}`:"";
grupy.forEach((t,n)=>legs.push({h,g,d:dat,t:t||"",sp:mkTyp(t,h,g,gr),k:kursy[n]&&grupy.length<=kursy.length||n===0?kursy[n]||null:null}))});
if(ku==null&&legs.length>1){const zk=legs.filter(l=>l.k);if(zk.length===1){ku=zk[0].k;zk[0].k=null}}
return{st,ku,wy,legs}}
const mkGracze=m=>["H","A"].flatMap(s=>((m.lab&&m.lab.zaw&&m.lab.zaw[s])||[]).map(([n])=>[n,s]));
// ---- rozliczanie i pieniądze
const mkKurs=k=>{const kk=k.legs.map(l=>l.k);if(kk.length&&kk.every(x=>x>1)){return k.legs.reduce((s,l)=>s*(l.w==="z"?1:l.k),1)*(k.ku&&!k.legs.some(l=>l.w==="z")?k.ku/kk.reduce((a,b)=>a*b,1):1)}return k.ku||null};
const mkStan=k=>k.r!=null?k.r:k.legs.some(l=>l.w===false)?false:k.legs.length&&k.legs.every(l=>l.w===true||l.w==="z")?(k.legs.every(l=>l.w==="z")?"z":true):null;
function mkZwrot(k){const s=mkStan(k);if(s==null)return null;if(s===false)return 0;if(s==="z")return k.st;const b=k.st*(k.pod===false?1:.88)*(mkKurs(k)||1);return b>2280?b*.9:b}
function mkRozl(){if(!MKW)return;const dz=864e5;let zm=0;MKP.forEach(k=>k.legs.forEach(l=>{if(l.w!=null)return;const t=l.d?mkDz(l.d):null,od=t!=null?t-dz:k.ts-1.5*dz,doo=t!=null?t+dz:k.ts+21*dz;
const r=mkMecz(l.h,l.g,MKW,od,doo);if(!r)return;l.w2=r.w;if(!l.sp)l.sp=mkTyp(l.t,r.h,r.g,Object.keys(r.z||{}).map(n=>[n,""]));const w=mkWyn(l.sp,r);if(w!=null){l.w=w;zm++}}));if(zm)mkZap()}
async function mkWczytWyn(){if(MKW)return;try{MKW=window.WYN||await(await fetch("wyniki.json?"+Date.now())).json();mkRozl()}catch(e){MKW=null}}
// ---- widok
const zlt=v=>(v>0?"+":"")+v.toLocaleString("pl",{minimumFractionDigits:0,maximumFractionDigits:2})+" zł";
function mkLeg(l,ki,li,e){const ik=l.w===true?"&#x2705;":l.w===false?"&#x274C;":l.w==="z"?"&#x21A9;&#xFE0F;":"&#x23F3;";
return`<div class="mkl"><span class="mki">${ik}</span><div><b>${esc(l.h)} &ndash; ${esc(l.g)}</b>${l.w2?` <span class="mkw">${esc(l.w2)}</span>`:""}<small>${esc(l.sp?mkOpis(l.sp,l.h,l.g):l.t||"bez opisu typu")}${l.k?` &middot; ${l.k.toFixed(2)}`:""}${l.d?` &middot; ${l.d.slice(0,5).replace("/",".")}`:""}</small></div>
<span class="mkr"><button data-mkw="${ki}|${li}|1" class="${l.w===true?"on":""}" aria-label="Weszło">&#10003;</button><button data-mkw="${ki}|${li}|0" class="${l.w===false?"on":""}" aria-label="Nie weszło">&#10007;</button><button data-mkw="${ki}|${li}|z" class="${l.w==="z"?"on":""}" aria-label="Zwrot">&#8617;</button></span></div>`}
function mkKarta(k,i){const s=mkStan(k),z=mkZwrot(k),ku=mkKurs(k);
return`<article class="tdk mkk ${s===true?"wyg":s===false?"prz":""}"><div class="tdtop"><span>${new Date(k.ts).toLocaleDateString("pl")}</span><span>${k.legs.length} ${odm(k.legs.length,"zdarzenie","zdarzenia","zdarzeń")}</span><span class="tdczas">${s===true?"wygrany":s===false?"przegrany":s==="z"?"zwrot":"w grze"}</span></div>
<div class="mkkw"><div><small>Stawka</small><b>${k.st.toLocaleString("pl")} zł</b></div><div><small>Kurs</small><b>${ku?ku.toFixed(2):"&ndash;"}</b></div>
<div><small>${s==null?"Do wygrania":"Wynik"}</small><b class="${s==null?"":z-k.st>=0?"np":"nm"}">${s==null?(ku?((b=>b>2280?b*.9:b)(k.st*(k.pod===false?1:.88)*ku)).toFixed(2)+" zł":"&ndash;"):zlt(z-k.st)}</b></div></div>
${k.legs.map((l,j)=>mkLeg(l,i,j)).join("")}<div class="mkstopka"><button data-mkdel="${i}">Usuń kupon</button></div></article>`}
function mkEdyt(){const k=MKD;return`<div class="anbox"><h3 class="antyt" style="margin-top:0">Sprawdź i zapisz</h3>
${k.legs.length?"":'<p class="m">Nie znalazłem meczów w tym tekście. Dodaj zdarzenie ręcznie albo wklej jeszcze raz.</p>'}
${k.legs.map((l,i)=>`<div class="mke"><div class="mke-m"><input data-mke="${i}|h" value="${esc(l.h)}" placeholder="Gospodarz"><span>&ndash;</span><input data-mke="${i}|g" value="${esc(l.g)}" placeholder="Gość"><button data-mkx="${i}" aria-label="Usuń zdarzenie">&times;</button></div>
<div class="mke-t"><input data-mke="${i}|t" value="${esc(l.t)}" placeholder="Typ, np. rożne powyżej 9.5"><input data-mke="${i}|k" value="${l.k||""}" inputmode="decimal" placeholder="kurs" class="kr"></div>
<small class="${l.sp?"np":"nm"}" data-mko="${i}">${l.sp?"Rozpoznano: "+esc(mkOpis(l.sp,l.h,l.g)):"Nie rozpoznaję typu, rozliczysz go ręcznie"}</small></div>`).join("")}
<button class="kbt sz" data-mkadd>+ Dodaj zdarzenie</button>
<div class="mkform"><label>Stawka <input data-mkf="st" inputmode="decimal" value="${k.st||""}" placeholder="10"> zł</label><label>Kurs łączny <input data-mkf="ku" inputmode="decimal" value="${k.ku||""}" placeholder="z kursów"></label>
<label><input type="checkbox" data-mkf="pod"${k.pod===false?"":" checked"}> podatek 12%</label></div>
<p class="nm" id="mkBlad"></p><button class="kbt" data-mkok>Zapisz kupon</button> <button class="kbt sz" data-mkanul>Anuluj</button></div>`}
function mkHTML(){const roz=[],gra=[];MKP.forEach((k,i)=>(mkStan(k)==null?gra:roz).push([k,i]));const po=(a,b)=>b[0].ts-a[0].ts;roz.sort(po);gra.sort(po);
const st=roz.reduce((s,[k])=>s+k.st,0),bil=roz.reduce((s,[k])=>s+mkZwrot(k)-k.st,0),wyg=roz.filter(([k])=>mkStan(k)===true).length,wg=gra.reduce((s,[k])=>s+k.st,0);
let c=0;const a=roz.slice().reverse().map(([k])=>c+=mkZwrot(k)-k.st);let wyk="";if(a.length>1){const b=[0,...a],lo=Math.min(...b),hi=Math.max(...b),y=v=>94-(v-lo)/((hi-lo)||1)*88;
wyk=`<svg class="mkwyk" viewBox="0 0 600 100" preserveAspectRatio="none" role="img" aria-label="Bilans kuponów w czasie"><line x1="0" x2="600" y1="${y(0)}" y2="${y(0)}" stroke="#888" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/><polyline fill="none" stroke="${bil>=0?"#2FA86B":"#E05A47"}" stroke-width="2.5" vector-effect="non-scaling-stroke" points="${b.map((v,i)=>`${i/(b.length-1)*600},${y(v)}`).join(" ")}"/></svg>`}
return`<div class="tdhead"><h2>Moje kupony</h2><p class="m">Wklej kupon, a strona sama go rozliczy i policzy twój prawdziwy bilans. Kupony zostają tylko w tej przeglądarce.</p></div>
${MKP.length?`<div class="mksum"><div><small>Bilans</small><b class="${bil>=0?"np":"nm"}">${zlt(bil)}</b></div><div><small>Wygrane kupony</small><b>${wyg}/${roz.length}</b></div><div><small>Zwrot z postawionych</small><b>${st?(bil/st*100>0?"+":"")+(bil/st*100).toFixed(1)+"%":"&ndash;"}</b></div><div><small>W grze</small><b>${wg.toLocaleString("pl")} zł</b></div></div>${wyk}`:""}
${MKD?mkEdyt():`<div class="anbox"><textarea id="mkTxt" rows="6" placeholder="Wklej tu skopiowany kupon, np.&#10;Sporting - Estoril&#10;Powyżej 2.5 goli&#10;1.55&#10;Stawka 20 zł"></textarea>
<div class="mkbtn"><button class="kbt" data-mkczyt>Odczytaj tekst</button><label class="kbt sz">&#x1F4F7; Zrzut ekranu<input type="file" accept="image/*" id="mkPlik" hidden></label><button class="kbt sz" data-mkpusty>Wpisz ręcznie</button></div></div>`}
<p class="m" id="mkInfo" role="status">${esc(MKI)}</p>
${gra.length?`<h3 class="antyt">W grze (${gra.length})</h3><div class="tdlista">${gra.map(([k,i])=>mkKarta(k,i)).join("")}</div>`:""}
${roz.length?`<h3 class="antyt">Rozliczone (${roz.length})</h3><div class="tdlista">${roz.map(([k,i])=>mkKarta(k,i)).join("")}</div>`:""}
<div class="mkbtn"><button class="kbt sz" data-mkkopia>Kopia zapasowa</button></div><p class="m">Kopię wklejasz w to samo pole na innym urządzeniu. W pucharach z dogrywką sprawdź wynik: bukmacher zwykle liczy 90 minut.</p>`}
// rysuje tylko, gdy coś się zmieniło (inaczej animacja startowałaby od nowa, a wpisywany tekst by znikał)
let mkOst=null;const mkRys=(cicho)=>{const h=mkHTML();if(h===mkOst)return;const tx=document.getElementById("mkTxt"),v=tx?tx.value:"";mkOst=h;moje.toggleAttribute("data-cicho",!!cicho);moje.innerHTML=h;
if(cicho&&v&&document.getElementById("mkTxt"))document.getElementById("mkTxt").value=v};
function mkPrzyjmij(t){MKI="";if(/^\\s*\\{"kupony"/.test(t)){try{const n=JSON.parse(t).kupony.filter(k=>k&&k.ts&&Array.isArray(k.legs)&&k.st>0&&!MKP.some(x=>x.ts===k.ts));MKP.push(...n);mkZap();MKI=`Wczytano kuponów: ${n.length}.`;mkRozl()}catch(e){MKI="Ta kopia jest uszkodzona."}mkRys();return}
MKD=Object.assign({pod:true},mkCzyt(t));mkRys()}
// zrzut ekranu: tekst odczytywany na urządzeniu (Tesseract), obraz nigdzie nie jest wysyłany
let mkWorker=null;
async function mkObraz(plik){const inf=t=>{MKI=t;const e=document.getElementById("mkInfo");if(e)e.textContent=t};inf("Wczytuję zrzut…");try{
const im=await createImageBitmap(plik),sk=Math.min(3,Math.max(1,1800/im.width)),c=document.createElement("canvas");c.width=im.width*sk;c.height=im.height*sk;const x=c.getContext("2d",{willReadFrequently:true});x.drawImage(im,0,0,c.width,c.height);
const d=x.getImageData(0,0,c.width,c.height),p=d.data;let s=0;for(let i=0;i<p.length;i+=40)s+=p[i]*.3+p[i+1]*.59+p[i+2]*.11;const ciem=s/(p.length/40)<128;
for(let i=0;i<p.length;i+=4){let v=p[i]*.3+p[i+1]*.59+p[i+2]*.11;if(ciem)v=255-v;v=Math.max(0,Math.min(255,(v-128)*1.35+128));p[i]=p[i+1]=p[i+2]=v}x.putImageData(d,0,0);
if(!window.Tesseract){inf("Pobieram czytnik tekstu (tylko za pierwszym razem)…");await new Promise((ok,zle)=>{const q=document.createElement("script");q.src="https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js";q.onload=ok;q.onerror=()=>zle(new Error("sieć"));document.head.appendChild(q)})}
if(!mkWorker)mkWorker=await Tesseract.createWorker("pol",1,{logger:m=>{if(m.status==="recognizing text")inf(`Czytam zrzut… ${Math.round(m.progress*100)}%`)}});
const {data}=await mkWorker.recognize(c);mkPrzyjmij(data.text);inf(MKD&&MKD.legs.length?"Sprawdź, czy wszystko się zgadza: odczyt ze zrzutu bywa niedokładny.":"Nie udało się odczytać meczów ze zrzutu. Spróbuj wkleić tekst albo wpisz ręcznie.")}
catch(e){inf("Nie udało się odczytać zrzutu. Sprawdź internet albo wklej kupon jako tekst.")}}
function mkZPanelu(){if(!K.size)return;const legs=[...K].map(([id,k])=>{const x=ID[id];return{h:x.m.h,g:x.m.g,d:x.m.data,t:x.typ,sp:x.spec||null,k:+(+k).toFixed(2)}});
MKD={st:+stawka.value||null,ku:null,pod:true,legs};MKI="";kpanel.classList.remove("otw");document.querySelector("[data-tab=moje]").click()}
document.addEventListener("click",e=>{const q=s=>e.target.closest(s);let b;
if(q("[data-mkczyt]")){const t=document.getElementById("mkTxt").value;if(t.trim())mkPrzyjmij(t);return}
if(q("[data-mkpusty]")){MKD={st:null,ku:null,pod:true,legs:[{h:"",g:"",d:"",t:"",sp:null,k:null}]};MKI="";mkRys();return}
if(q("[data-mkanul]")){MKD=null;MKI="";mkRys();return}
if(q("[data-mkadd]")){MKD.legs.push({h:"",g:"",d:"",t:"",sp:null,k:null});mkRys();return}
if(b=q("[data-mkx]")){MKD.legs.splice(+b.dataset.mkx,1);mkRys();return}
if(q("[data-mkok]")){const zle=t=>{document.getElementById("mkBlad").textContent=t};MKD.legs=MKD.legs.filter(l=>l.h&&l.g);
if(!MKD.legs.length)return zle("Wpisz przynajmniej jeden mecz.");if(!(MKD.st>0))return zle("Wpisz stawkę.");if(!MKD.ku&&!MKD.legs.every(l=>l.k>1))return zle("Wpisz kurs łączny albo kurs przy każdym zdarzeniu.");
MKP.push({ts:Date.now(),st:MKD.st,ku:MKD.ku||null,pod:MKD.pod,legs:MKD.legs});MKD=null;MKI="Kupon zapisany.";mkZap();mkRozl();mkRys();return}
if(b=q("[data-mkw]")){const [i,j,w]=b.dataset.mkw.split("|"),l=MKP[i].legs[j],n=w==="1"?true:w==="0"?false:"z";l.w=l.w===n?null:n;mkZap();mkRys();return}
if(b=q("[data-mkdel]")){if(b.dataset.pewne){MKP.splice(+b.dataset.mkdel,1);mkZap();mkRys()}else{b.dataset.pewne=1;b.textContent="Na pewno usunąć? Kliknij jeszcze raz"}return}
if(b=q("[data-mkkopia]")){const t=JSON.stringify({kupony:MKP});(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).then(()=>b.textContent="Skopiowano do schowka",()=>prompt("Skopiuj:",t));return}
if(q("#postaw"))mkZPanelu()});
document.addEventListener("input",e=>{const i=e.target.closest("[data-mke]");if(i){const [n,p]=i.dataset.mke.split("|"),l=MKD.legs[n];l[p]=p==="k"?(mkL(i.value)||null):i.value;
if(p!=="k"){const m=mkMecz(l.h,l.g,D);if(p!=="t")l.d=m?m.data:"";l.sp=mkTyp(l.t,l.h,l.g,m?mkGracze(m):[]);const o=document.querySelector(`[data-mko="${n}"]`);o.className=l.sp?"np":"nm";o.textContent=l.sp?"Rozpoznano: "+mkOpis(l.sp,l.h,l.g):"Nie rozpoznaję typu, rozliczysz go ręcznie"}return}
const f=e.target.closest("[data-mkf]");if(f)MKD[f.dataset.mkf]=f.type==="checkbox"?f.checked:mkL(f.value)||null});
document.addEventListener("change",e=>{if(e.target.id==="mkPlik"&&e.target.files[0])mkObraz(e.target.files[0])});
document.addEventListener("paste",e=>{if(moje.classList.contains("panel-ukryty"))return;const f=[...(e.clipboardData?.files||[])].find(f=>f.type.startsWith("image/"));if(f){e.preventDefault();mkObraz(f)}});
if(MKP.some(k=>mkStan(k)==null))mkWczytWyn();
const PANELE={moje:["moje"],mecze:["lista"],zaw:["lista"],vb:["vb"],gen:["gen"],stan:["stan"],td:["td"],an:["an"],spec:["spec"]};
const RYSUJ={moje:()=>{mkRys();mkWczytWyn().then(()=>{if(!MKD)mkRys(true)})},td:()=>td.innerHTML=tdHTML(),an:()=>an.innerHTML=anHTML(),spec:()=>spec.innerHTML=specHTML()};
taby.addEventListener("click",e=>{const b=e.target.closest("[data-tab]");if(!b)return;
taby.querySelectorAll("[data-tab]").forEach(x=>x.classList.toggle("on",x===b));
const widoczne=new Set(PANELE[b.dataset.tab]||[]);
for(const ids of Object.values(PANELE))ids.forEach(id=>document.getElementById(id).classList.toggle("panel-ukryty",!widoczne.has(id)));
if(RYSUJ[b.dataset.tab])RYSUJ[b.dataset.tab]();
{const bez=["td","an","spec","moje"].includes(b.dataset.tab);filtrDet.style.display=dni.style.display=filtrTog.style.display=filtrBox.style.display=bez?"none":"";
chipy.style.display=bez||b.dataset.tab==="zaw"||(TRYB==="zaw"&&b.dataset.tab!=="mecze")?"none":""}
if(b.dataset.tab==="mecze"||b.dataset.tab==="zaw"){const nowy=b.dataset.tab;if(nowy!==TRYB){TRYB=nowy;
chipy.style.display=katL.style.display=TRYB==="zaw"?"none":"";if(TRYB==="zaw"){RK="";kat.value="";chipy.querySelectorAll("[data-rk]").forEach(c=>c.classList.toggle("on",c.dataset.rk===""))}rys()}}
if(b.dataset.tab==="vb")vb.open=true;if(b.dataset.tab==="gen")gen.open=true;scrollTo({top:0})});
["vb","gen"].forEach(id=>document.getElementById(id).classList.add("panel-ukryty"));
// pasek na górze: przewijasz w dół - chowa się, w górę - wraca (na telefonie i tak odjeżdża ze stroną)
(()=>{const H=document.querySelector("header");let py=scrollY,suma=0;
addEventListener("scroll",()=>{const y=Math.max(0,scrollY),d=y-py;py=y;if(!d)return;suma=Math.sign(d)===Math.sign(suma)?suma+d:d;
if(y<=H.offsetHeight){if(d<0||y<60)H.classList.remove("schowany");return}
if(suma>12&&!(document.activeElement&&document.activeElement.matches("input,select")&&H.contains(document.activeElement)))H.classList.add("schowany");else if(suma<-12)H.classList.remove("schowany")},{passive:true});
H.addEventListener("focusin",()=>H.classList.remove("schowany"))})();
// ================= RUCH =================
// Sam ruch, bez zmiany wyglądu. Wyłączony, gdy telefon ma włączone "Ogranicz ruch".
(()=>{if(matchMedia("(prefers-reduced-motion: reduce)").matches||!Element.prototype.animate||!window.IntersectionObserver)return;
const SPR="cubic-bezier(.2,.8,.2,1)",ODB="cubic-bezier(.3,1.5,.5,1)";
const BLOK=".mecz,.tdk,.ank,.spbox,.top3,.anbox,.mksum,.gk";
// na telefonie wszystko wolniej - na małym ekranie ten sam ruch wydaje się dużo szybszy
const TEL=matchMedia("(pointer:coarse)").matches||innerWidth<=640,TP=TEL?1.8:1.15;
Element.prototype.rusz=function(k,o){return this.animate(k,{...o,duration:o.duration*TP,delay:(o.delay||0)*TP})};
const WID=new Set();let tabT=performance.now();
const widac=e=>e.getClientRects().length>0;
// liczby nabijają się od zera; na końcu zawsze wraca dokładnie ten sam tekst
function licz(el){[...el.querySelectorAll(".p,.tdp>b,.wdlt b,.mksum b,.top3 .ser-w b")].filter(b=>!b.children.length&&widac(b)).slice(0,14).forEach((b,i)=>{
const tx=b.textContent,m=/^([+-]?)(\\d+)([.,]\\d+)?(%| zł|\\/\\d+)$/.exec(tx);if(!m)return;const cel=+(m[2]+(m[3]||"").replace(",",".")),mj=m[3]?m[3].length-1:0,t0=performance.now()+i*35*TP;
b.style.minWidth=b.offsetWidth+"px";
const k=n=>{const q=Math.max(0,Math.min(1,(n-t0)/(750*TP))),e=1-Math.pow(1-q,3);if(q>=1||!b.isConnected){b.textContent=tx;return}
let t=(cel*e).toFixed(mj);if(m[3]&&m[3][0]===",")t=t.replace(".",",");b.textContent=m[1]+t+m[4];requestAnimationFrame(k)};requestAnimationFrame(k)})}
// treść wchodzi element po elemencie
const wiersze=(el,sel,op=90)=>[...el.querySelectorAll(sel)].filter(widac).slice(0,14).forEach((x,i)=>
x.rusz([{opacity:0,transform:"translateY(12px)"},{opacity:1,transform:"none"}],{duration:420,delay:op+i*38,easing:SPR,fill:"backwards"}));
// kafelki otwierają się jak klapki
const klapki=(L,op=0)=>L.filter(widac).slice(0,16).forEach((x,i)=>
x.rusz([{opacity:0,transform:"perspective(500px) rotateX(-88deg) translateY(-6px)"},{opacity:1,offset:.45},{transform:"perspective(500px) rotateX(10deg)",offset:.75},{opacity:1,transform:"none"}],{duration:560,delay:op+i*65,easing:SPR,fill:"backwards"}));
// skad: 1 = karta wjeżdża od dołu, -1 = od góry (przewijanie w górę); znow = karta była już pokazana
function wejdz(el,i,skad,znow){const T=performance.now();if(T-(el._t||-1e9)<250)return;el._t=T;const d=Math.min(i,6)*70;
el.getAnimations({subtree:true}).forEach(a=>{if(a instanceof CSSAnimation){a.currentTime=0;a.updatePlaybackRate(1/TP);a.play()}});
if(!el.matches(".tdk")||skad)el.rusz([{opacity:0,transform:`translateY(${(skad||1)*(TEL?56:30)}px) scale(${TEL?.93:.97})`},{opacity:1,transform:"none"}],{duration:560,delay:d,easing:SPR,fill:"backwards"});
if(znow)return;wiersze(el,".wrap tr:not(:first-child),.kont p,.mkl,.top3-w,.serw,.gk li",d+110);klapki([...el.querySelectorAll(".mkkw>div,.tdpill")].concat(el.matches(".mksum")?[...el.children]:[]),d+120);licz(el)}
const kl_=el=>el.dataset.mk?TRYB+el.dataset.mk:null;
// karta poza ekranem czeka ukryta i wjeżdża, gdy przewiniesz do niej (w dół i w górę)
const odkryj=(el,i,skad)=>{if(!el.classList.contains("czeka"))return;el.classList.remove("czeka");const k=kl_(el),znow=k?WID.has(k):!!el._byl;if(k)WID.add(k);el._byl=1;wejdz(el,i,skad,znow)};
const WYJ=new IntersectionObserver(es=>es.forEach(z=>{if(!z.isIntersecting&&widac(z.target))z.target.classList.add("czeka")}));
const OKO=new IntersectionObserver(es=>{let i=0;es.forEach(z=>{if(z.isIntersecting)odkryj(z.target,i++,z.boundingClientRect.top<0?-1:1)})},{rootMargin:"0px 0px -7% 0px"});
addEventListener("scroll",()=>{if(innerHeight+scrollY>=document.documentElement.scrollHeight-60)document.querySelectorAll(".czeka").forEach(x=>{const r=x.getBoundingClientRect();if(r.width&&r.top<innerHeight&&r.bottom>0)odkryj(x,0,1)})},{passive:true});
const cisza=el=>el.getAnimations({subtree:true}).forEach(a=>{try{a.finish()}catch(e){}});
const patrz=el=>{WYJ.unobserve(el);OKO.unobserve(el);WYJ.observe(el);OKO.observe(el)};
function obejrzyj(el){if(el.closest("#moje")&&performance.now()-tabT>900){cisza(el);return}const k=kl_(el);if(k&&WID.has(k)){cisza(el);patrz(el);return}pokaz(el)}
// widoczne od razu ruszają jeszcze przed narysowaniem klatki, reszta dopiero po przewinięciu
let kol=0,kolT=0;function pokaz(el){const r=el.getBoundingClientRect();if(r.width&&r.top<innerHeight&&r.bottom>0){const n=performance.now();if(n-kolT>60)kol=0;kolT=n;el.classList.remove("czeka");const k=kl_(el);if(k)WID.add(k);el._byl=1;wejdz(el,kol++,0)}patrz(el)}
new MutationObserver(ms=>{const S=new Set();ms.forEach(m=>m.addedNodes.forEach(n=>{if(n.nodeType!==1)return;if(n.matches(BLOK))S.add(n);n.querySelectorAll(BLOK).forEach(x=>S.add(x))}));if(moje.hasAttribute("data-cicho")){moje.removeAttribute("data-cicho");cisza(moje);S.forEach(x=>{if(moje.contains(x))S.delete(x)})}S.forEach(obejrzyj)}).observe(document.querySelector("main"),{childList:true,subtree:true});
document.querySelectorAll(BLOK).forEach(obejrzyj);
klapki([...kpi.children],150);
document.querySelectorAll("#chipy .chip,#dni .chip,#taby .tab").forEach((c,i)=>{if(i<26)c.rusz([{opacity:0,filter:"blur(6px)",transform:"scale(.85)"},{opacity:1,filter:"blur(0)",transform:"none"}],{duration:380,delay:200+i*28,easing:SPR,fill:"backwards"})});
// ---- cząsteczki
let PL=null,CZ=[];
function plotno(){if(PL)return PL;PL=document.createElement("canvas");PL.setAttribute("aria-hidden","true");PL.style.cssText="position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:60";document.body.appendChild(PL);
PL.width=innerWidth;PL.height=innerHeight;const g=PL.getContext("2d");let p=performance.now();
const krok=n=>{const dt=Math.min(40,n-p)/16.7;p=n;g.clearRect(0,0,PL.width,PL.height);CZ=CZ.filter(c=>n-c.t<c.z);
for(const c of CZ){const w=n-c.t;if(w>0){c.x+=c.vx*dt;c.y+=c.vy*dt;c.vy+=c.g*dt;c.vx*=.985}g.globalAlpha=w<0?1:Math.max(0,1-w/c.z);g.fillStyle=c.k;g.fillRect(c.x,c.y,c.r,c.r)}
if(CZ.length)requestAnimationFrame(krok);else{PL.remove();PL=null}};requestAnimationFrame(krok);return PL}
// element zamienia się w pył: rysujemy jego tekst i rozbijamy na punkty
function pyl(el){const R=el.getBoundingClientRect(),o=el.closest("#kpanel"),O=o?o.getBoundingClientRect():{top:0,bottom:innerHeight};if(!R.width||R.width*R.height>6e5)return;
const c=document.createElement("canvas");c.width=Math.ceil(R.width);c.height=Math.ceil(R.height);const g=c.getContext("2d",{willReadFrequently:true});g.textBaseline="middle";
const w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT),r=document.createRange();let n;while(n=w.nextNode()){const s=getComputedStyle(n.parentElement);g.font=`${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;g.fillStyle=s.color;
for(const m of n.data.matchAll(/\\S+/g)){r.setStart(n,m.index);r.setEnd(n,m.index+m[0].length);const b=r.getClientRects()[0];if(b)g.fillText(m[0],b.left-R.left,b.top-R.top+b.height/2)}}
const d=g.getImageData(0,0,c.width,c.height).data,t=performance.now();let P=[];
for(let y=0;y<c.height;y+=2){const Y=R.top+y;if(Y<O.top||Y>O.bottom)continue;for(let x=0;x<c.width;x+=2){const i=(y*c.width+x)*4;if(d[i+3]>90)P.push([x,Y,`rgb(${d[i]},${d[i+1]},${d[i+2]})`])}}
const co=Math.max(1,P.length/2600);for(let i=0;i<P.length;i+=co){const [x,Y,k]=P[Math.floor(i)];CZ.push({x:R.left+x,y:Y,k,r:1.7,t:t+x/c.width*260*TP+Math.random()*90,z:(520+Math.random()*420)*TP,vx:.3+Math.random()*1.5,vy:-.9+Math.random()*1.1,g:-.012})}
if(CZ.length)plotno()}
function iskry(b,k,ile=16,sila=2.6){const R=b.getBoundingClientRect(),t=performance.now();for(let i=0;i<ile;i++){const a=i/ile*6.283+Math.random()*.4,v=sila*(.6+Math.random()*.7);
CZ.push({x:R.left+R.width/2,y:R.top+R.height/2,k,r:3,t,z:(480+Math.random()*260)*TP,vx:Math.cos(a)*v,vy:Math.sin(a)*v,g:.07})}plotno()}
const hop=(b,s=1.35)=>b&&b.rusz([{transform:"scale(.6)"},{transform:`scale(${s})`,offset:.45},{transform:"scale(1)"}],{duration:420,easing:ODB});
// po usunięciu reszta listy płynnie się dosuwa
function zsun(sel,idx,stare){requestAnimationFrame(()=>document.querySelectorAll(sel).forEach((x,i)=>{const s=stare[i>=idx?i+1:i];if(s==null)return;const dy=s-x.getBoundingClientRect().top;
if(Math.abs(dy)>1)x.rusz([{transform:`translateY(${dy}px)`},{transform:"none"}],{duration:460,delay:i>=idx?140:0,easing:SPR,fill:"backwards"})}))}
const usun=(el,sel)=>{const L=[...document.querySelectorAll(sel)],i=L.indexOf(el);if(i<0)return;const s=L.map(x=>x.getBoundingClientRect().top);pyl(el);zsun(sel,i,s)};
const zielony=()=>getComputedStyle(document.documentElement).getPropertyValue("--win").trim()||"#2FA86B",zolty=()=>getComputedStyle(document.documentElement).getPropertyValue("--amber").trim()||"#F2B33D";
// nasłuch przed właściwą obsługą kliknięć: tu element jeszcze istnieje
document.addEventListener("click",e=>{const q=s=>e.target.closest&&e.target.closest(s);let b;
if(b=q("[data-us]"))return usun(b.closest(".kp"),"#kpoz .kp");
if((b=q("[data-mkdel]"))&&b.dataset.pewne)return usun(b.closest(".tdk"),"#moje .mkk");
if(b=q("[data-mkx]"))return usun(b.closest(".mke"),"#moje .mke");
if(q("#czysc")){document.querySelectorAll("#kpoz .kp").forEach(pyl);return}
if(b=q(".dod[data-id]")){const id=b.dataset.id,nowy=!K.has(id),A=b.getBoundingClientRect();requestAnimationFrame(()=>{hop(document.querySelector(`.dod[data-id="${id}"]`));if(!nowy)return;
const B=kbtn.getBoundingClientRect();if(!B.width)return;const f=document.createElement("span");f.textContent="🎫";f.setAttribute("aria-hidden","true");f.style.cssText=`position:fixed;left:${A.left+A.width/2-11}px;top:${A.top+A.height/2-13}px;font-size:22px;line-height:26px;z-index:61;pointer-events:none`;document.body.appendChild(f);
const dx=B.left+B.width/2-A.left-A.width/2,dy=B.top+B.height/2-A.top-A.height/2;
f.rusz([{transform:"scale(.5)"},{transform:`translate(${dx*.35}px,${Math.min(dy*.35,0)-70}px) scale(1.25) rotate(-12deg)`,offset:.4},{transform:`translate(${dx}px,${dy}px) scale(.45) rotate(10deg)`,opacity:.7}],{duration:620,easing:"cubic-bezier(.45,.05,.55,.95)"}).onfinish=()=>{f.remove();iskry(kbtn,zolty(),10,2)}});return}
if(b=q("[data-ul]")){const k=b.dataset.ul,wl=!UL.has(k);requestAnimationFrame(()=>{const n=[...document.querySelectorAll("[data-ul]")].find(x=>x.dataset.ul===k&&widac(x));if(n){hop(n,1.6);if(wl)iskry(n,zolty())}});return}
if(b=q("[data-mkw]")){const k=b.dataset.mkw,ki=+k.split("|")[0],byl=MKP[ki]&&mkStan(MKP[ki]);requestAnimationFrame(()=>{const n=document.querySelector(`[data-mkw="${k}"]`);if(!n||!n.classList.contains("on"))return;hop(n);if(k.endsWith("|1"))iskry(n,zielony(),12);
if(byl!==true&&mkStan(MKP[ki])===true)iskry(n,zolty(),60,5)});return}
if(q("[data-tabopen]"))return void setTimeout(()=>[...document.querySelectorAll(".lab:not(.panel-ukryty) .tz tbody tr")].filter(widac).slice(0,16).forEach((t,y)=>[...t.children].slice(0,12).forEach((c,x)=>
c.rusz([{opacity:0,transform:`translateY(-${10+(x*7+y*5)%18}px) rotate(${(x+y)%2?8:-8}deg)`},{opacity:1,transform:"none"}],{duration:420,delay:y*30+(x*53+y*31)%160,easing:ODB,fill:"backwards"}))),0);
if(q(".mecz .top"))return void requestAnimationFrame(()=>{const m=e.target.closest(".mecz");if(m&&!m.classList.contains("zw")){wiersze(m,".wrap tr:not(:first-child),.kont p",40);licz(m)}});
if(q("#kbtn"))requestAnimationFrame(()=>{if(kpanel.classList.contains("otw")){kpanel.rusz([{opacity:0,transform:"translateY(26px) scale(.96)"},{opacity:1,transform:"none"}],{duration:380,easing:SPR});wiersze(kpanel,".kp",60)}});
if(q("#taby [data-tab]")){tabT=performance.now();WID.clear();requestAnimationFrame(()=>document.querySelectorAll(BLOK).forEach(x=>{x.classList.remove("czeka");x._byl=0;if(widac(x))pokaz(x)}))}
},true);
document.addEventListener("input",e=>{const b={min:"minv",minf:"minfv"}[e.target.id];if(b)document.getElementById(b).rusz([{transform:"translateY(-5px) scale(1.3)"},{transform:"none"}],{duration:220,easing:SPR})});
})();

// liczby na górze
(()=>{const dz=new Date(),d=`${String(dz.getDate()).padStart(2,"0")}/${String(dz.getMonth()+1).padStart(2,"0")}/${dz.getFullYear()}`;
const dzis=D.filter(m=>m.data===d).length,pewne=D.reduce((s,m)=>s+m.typy.filter(x=>x.p>=80&&x.kat!=="zaw").length,0),
val=D.reduce((s,m)=>s+m.typy.filter(x=>x.value).length,0);
kpi.innerHTML=`<span><b>${D.length}</b>${odm(D.length,"mecz","mecze","meczów")} (dziś ${dzis})</span><span><b>${pewne}</b>${odm(pewne,"typ","typy","typów")} od 80%</span><span><b>${val}</b>${odm(val,"value bet","value bety","value betów")}</span>`+
(STAN.wczoraj?`<span><b>${STAN.wczoraj[0]}/${STAN.wczoraj[1]}</b>wczoraj weszło</span>`:"")})();
// stan danych
(()=>{const z=(ok,t)=>`<span class="${ok?"ok":"zle"}">${ok?"&#10003;":"&#10007;"}</span> ${t}`;
const L=Object.entries(STAN.ligi||{}).sort((a,b)=>b[1]-a[1]).map(([l,n])=>`${l}: ${n}`).join(", ")||"brak meczów";
stan.innerHTML=`<div class="k"><h3 style="margin:0 0 10px;font-family:var(--cond);font-size:22px">Stan danych</h3>
<p class="m">Co się pobrało przy ostatnim odświeżeniu (${STAN.czas}). Strona odświeża się sama: w tygodniu o 8, 18 i 23, w weekend o 10, 13, 16, 18, 20 i 23.</p>
<div class="stan-g">
<div><b>${D.length}</b>meczów w najbliższych dniach<br><span class="m">${L}</span></div>
<div><b>${STAN.baza??0}</b>rozliczonych meczów w bazie<br><span class="m">${STAN.czeka??0} czeka na wynik</span></div>
<div><b>${STAN.kal?"włączona":"wyłączona"}</b>kalibracja procentów<br><span class="m">${STAN.kal?"procenty poprawione według tego, jak typy naprawdę wchodziły w backteście":"poprawka nie pomagała, więc procenty są prosto z modelu"}</span></div>
</div>
<div data-zb="nauka"><div class="zbh">${zbBtn("nauka","Nauka modelu")}</div>${nauHTML(STAN.nauka)}</div>
</div>`})();
// ===== Sprawdź własną linię =====
const KAL=__KAL__;const SPEC=__SPEC__;const NAU=__NAU__;
const kalibruj=(p,rk)=>krzywa(krzywa(p,KAL[rk]||KAL.wszystkie),NAU[rk]);   // backtest + nauka tygodniowa
const krzywa=(p,pk)=>{if(!pk||!pk.length)return p;
const c=v=>Math.min(.99,Math.max(.01,v));if(p<=pk[0][0])return c(p+pk[0][1]-pk[0][0]);if(p>=pk[pk.length-1][0])return c(p+pk[pk.length-1][1]-pk[pk.length-1][0]);
for(let i=0;i<pk.length-1;i++){const [x1,y1]=pk[i],[x2,y2]=pk[i+1];if(p>=x1&&p<=x2)return c(y1+(y2-y1)*(p-x1)/((x2-x1)||1))}return p};
const pois=(k,l)=>{let r=Math.exp(-l);for(let i=1;i<=k;i++)r*=l/i;return r};
const powyzej=(lin,l)=>{let s=0;for(let k=0;k<=Math.floor(lin);k++)s+=pois(k,l);return 1-s};
// ---- kalkulator na żywo: oczekiwania z modelu skrócone do pozostałego czasu i poprawione tempem z boiska
const LIVEOTW=new Set(),LIVEST={},LIVE_WAGA={gole:2,rozne:1,kartki:1.2,strzaly:.7,celne:.8,faule:.8},MECZ_MIN=94;
function liveStan(m){const k=m.h+"|"+m.g+"|"+m.data;if(!LIVEST[k])LIVEST[k]={min:45,gh:0,ga:0,rk:"gole",cel:"mecz",lin:2.5,kurs:"",kursq:"",oh:"",oa:"",sh:"",sa:""};return LIVEST[k]}
function liveLicz(m,S){const L=lamFor(m,S.rk).l,mn=Math.min(Math.max(+S.min||0,0),MECZ_MIN),e=mn/MECZ_MIN,r=1-e,w=LIVE_WAGA[S.rk];
const teraz=S.rk==="gole"?[+S.gh||0,+S.ga||0]:[+S.oh||0,+S.oa||0];
const lr=[0,1].map(i=>{let rate=(L[i]*w+teraz[i])/(w+e);            // tempo na cały mecz po uwzględnieniu tego, co już było
if(S.rk==="gole"){const sl=lamFor(m,"strzaly"),so=[S.sh,S.sa][i];if(sl&&so!==""&&e>.05){const S0=sl.l[i];
rate*=Math.min(1.6,Math.max(.6,Math.pow((+so+S0*1)/(S0*(1+e)),.6)))}}return rate*r});
const cur=S.cel==="mecz"?teraz[0]+teraz[1]:teraz[S.cel==="h"?0:1],lam=S.cel==="mecz"?lr[0]+lr[1]:lr[S.cel==="h"?0:1];
const p=S.lin-cur<0?1:powyzej(S.lin-cur,lam);return{cur,lam,kon:cur+lam,p:Math.min(.995,Math.max(.005,p))}}
function liveWyn(m,S){const {cur,kon,p}=liveLicz(m,S),q=1-p,k=parseFloat(String(S.kurs).replace(",",".")),kq=parseFloat(String(S.kursq).replace(",","."));
const vb=(pp,kk)=>kk>1?`<span class="${pp*kk-1>0?"valb":"m"}">${pp*kk-1>0?`VALUE +${((pp*kk-1)*100).toFixed(0)}%`:`bez value (${((pp*kk-1)*100).toFixed(0)}%)`}</span>`:"";
return`<p class="m" style="text-align:center;margin:0">teraz ${cur} &middot; spodziewany koniec ok. ${kon.toFixed(1)}</p>
<div class="wyn"><div class="${p>=.5?"pow":""}"><b>${(p*100).toFixed(0)}%</b>powyżej ${S.lin.toFixed(1)}<br><small>uczciwy kurs ${(1/p).toFixed(2)}</small> ${vb(p,k)}</div>
<div class="${q>.5?"pow":""}"><b>${(q*100).toFixed(0)}%</b>poniżej ${S.lin.toFixed(1)}<br><small>uczciwy kurs ${(1/q).toFixed(2)}</small> ${vb(q,kq)}</div></div>`}
function liveHTML(m){const S=liveStan(m),dost=Object.keys(LIVE_WAGA).filter(r=>lamFor(m,r));if(!dost.includes(S.rk))S.rk="gole";
const pole=(n,v,ph,w)=>`<input inputmode="numeric" class="lvin" style="width:${w||52}px" data-lvin="${n}" value="${v}" placeholder="${ph}">`;
const gole=S.rk==="gole";
return`<div class="lvrow"><label>Minuta ${pole("min",S.min,"45",58)}</label><label>Wynik ${pole("gh",S.gh,"0",44)} : ${pole("ga",S.ga,"0",44)}</label></div>
<div class="seg">${dost.map(r=>`<button class="${r===S.rk?"on":""}" data-lv="rk" data-v="${r}">${RYN[r][0]}</button>`).join("")}</div>
<div class="seg male">${[["mecz","Cały mecz"],["h",m.h],["a",m.g]].map(([v,n])=>`<button class="${S.cel===v?"on":""}" data-lv="cel" data-v="${v}">${n}</button>`).join("")}</div>
${gole?`<div class="lvrow"><span class="m">Strzały do tej pory (opcjonalnie):</span><label>${m.h} ${pole("sh",S.sh,"–")}</label><label>${m.g} ${pole("sa",S.sa,"–")}</label></div>`:
`<div class="lvrow"><span class="m">${RYN[S.rk][0]} do tej pory:</span><label>${m.h} ${pole("oh",S.oh,"0")}</label><label>${m.g} ${pole("oa",S.oa,"0")}</label></div>`}
<div class="linia"><button data-lv="minus" aria-label="Zmniejsz linię">&minus;</button><span>${S.lin.toFixed(1)}</span><button data-lv="plus" aria-label="Zwiększ linię">+</button></div>
<div class="kursl">Kurs na żywo: powyżej ${pole("kurs",S.kurs,"1.85",64)} poniżej ${pole("kursq",S.kursq,"1.95",64)}</div>
<div class="lvwyn">${liveWyn(m,S)}</div>`}
const RYN={gole:["Gole",3,"bramki"],rozne:["Rożne",5,"rozne"],kartki:["Kartki",7,"kartki"],strzaly:["Strzały",9,"strzaly"],celne:["Celne",11,"strzaly"],faule:["Faule",13,"faule"]};
const LABOTW=new Set(),LABST={},TABOTW=new Set(),TABST={};
// ---- tabela zawodników: wiersze = zawodnicy, kolumny = ostatnie mecze drużyny
const dkey=t=>{const[d,mo,y]=t.split(".");return +(y+mo+d)};
function tabHTML(m){const k=m.h+"|"+m.g+"|"+m.data,Z=m.lab.zaw;
const S=TABST[k]||(TABST[k]={st:Z.H?"H":"A",zs:"sh",lin:.5});const gr=Z[S.st]||[];
const dost=Object.entries(ZST).filter(([,[,ix]])=>gr.some(([,rows])=>rows.filter(r=>r[ix]!=null).length>=2));
if(!dost.some(([x])=>x===S.zs))S.zs="sh";const i=ZST[S.zs][1];
const mecze={};gr.forEach(([,rows])=>rows.forEach(r=>{if(!mecze[r[0]])mecze[r[0]]=[r[1],r[2]]}));
const daty=Object.keys(mecze).sort((a,b)=>dkey(b)-dkey(a));
const wier=gr.map(([imie,rows])=>{const po={};rows.forEach(r=>po[r[0]]=r);const v=rows.map(r=>r[i]).filter(x=>x!=null);
return{imie,po,v,sr:v.length?sr(v):-1,nad:v.filter(x=>x>S.lin).length}}).sort((a,b)=>b.sr-a.sr);
const kom=(w,d)=>{const r=w.po[d];if(!r)return`<td class="n" title="nie grał">&ndash;</td>`;const x=r[i];
if(x==null)return`<td class="n" title="brak danych">?<small>${r[10]}'</small></td>`;
return`<td class="${x>S.lin?"t":"f"}" title="${d} ${r[2]?"u siebie":"wyjazd"} z ${r[1]} · ${r[10]} min">${x}<small>${r[10]}'</small></td>`};
return`<div class="seg">${["H","A"].filter(t=>Z[t]).map(t=>`<button class="${S.st===t?"on":""}" data-tset="st" data-v="${t}">${t==="H"?m.h:m.g}</button>`).join("")}</div>
<div class="seg male">${dost.map(([x,[n]])=>`<button class="${x===S.zs?"on":""}" data-tset="zs" data-v="${x}">${n}</button>`).join("")}</div>
<div class="linia"><button data-tset="minus" aria-label="Zmniejsz linię">&minus;</button><span>${S.lin.toFixed(1)}</span><button data-tset="plus" aria-label="Zwiększ linię">+</button></div>
<div class="tz"><table><thead><tr><th>Zawodnik</th><th>Śr.</th><th>Powyżej</th>${daty.map(d=>`<th title="${mecze[d][1]?"u siebie":"na wyjeździe"} z ${mecze[d][0]}">${d.slice(0,5)}<small>${mecze[d][1]?"&#x1F3E0;":"&#x2708;&#xFE0F;"} ${mecze[d][0]}</small></th>`).join("")}</tr></thead>
<tbody>${wier.map(w=>{const q=w.v.length?w.nad/w.v.length:0;return`<tr><td>${nieGra(m,S.st,w.imie)?'<span title="raczej nie zagra">&#x1F691;</span> ':""}${w.imie}</td><td class="sr">${w.sr<0?"&ndash;":w.sr.toFixed(1)}</td><td>${w.v.length?`<span class="pw ${q>=.8?"hi":q>=.5?"mid":"lo"}">${w.nad}/${w.v.length}</span>`:"&ndash;"}</td>${daty.map(d=>kom(w,d)).join("")}</tr>`}).join("")}</tbody></table></div>`}
const mByKey=k=>D.find(m=>m.h+"|"+m.g+"|"+m.data===k);
const sr=a=>a.length?a.reduce((s,x)=>s+x,0)/a.length:null;
// oczekiwane wartości: z modelu albo (gdy go brak) z historii znanej drużyny
function lamFor(m,rk){const L=m.lab.lam[rk];if(L)return{l:L,est:false};const i=RYN[rk][1];
const col=(rows,c)=>rows.map(r=>r[c]).filter(v=>v!=null);
const hOwn=sr(col(m.lab.hh,i)),hOpp=sr(col(m.lab.hh,i+1)),aOwn=sr(col(m.lab.ha,i)),aOpp=sr(col(m.lab.ha,i+1));
const lh=sr([hOwn,aOpp].filter(v=>v!=null)),la=sr([aOwn,hOpp].filter(v=>v!=null));
return lh==null||la==null?null:{l:[lh,la],est:true}}
const dostepne=m=>Object.keys(RYN).filter(r=>lamFor(m,r));
// ---- własna linia dla zawodnika (wiersz: data, rywal, dom, gole, asysty, strzały, celne, kartki, faule, faulowany, minuty)
const ZST={sh:["Strzały",5],sot:["Celne",6],gol:["Gole",3],as:["Asysty",4],kar:["Kartki",7],fc:["Faule",8],fs:["Faulowany",9],tk:["Odbiory",11],it:["Przechwyty",12]};
const zstDost=(m,S)=>Object.entries(ZST).filter(([k_,[,i]])=>zawGracz(m,S)[1].filter(r=>r[i]!=null).length>=3);
const zawLista=m=>{const z=(m.lab&&m.lab.zaw)||{};return[...(z.H||[]).map((p,i)=>["H",i,p]),...(z.A||[]).map((p,i)=>["A",i,p])]};
const zawGracz=(m,S)=>(m.lab.zaw[S.zp[0]]||[])[S.zp[1]];
const zawLinia=(m,S)=>{if(!zstDost(m,S).some(([k_])=>k_===S.zs))S.zs="sh";S.zlin=Math.floor(sr(zawGracz(m,S)[1].map(r=>r[ZST[S.zs][1]]).filter(x=>x!=null)))+.5};
function zawStart(m,S){const L=zawLista(m);if(!L.length)return false;if(!S.zp){
const b=L.slice().sort((x,y)=>sr(y[2][1].map(r=>r[5]))-sr(x[2][1].map(r=>r[5])))[0];S.zp=[b[0],b[1]];S.zs="sh";zawLinia(m,S)}return true}
const segRyn=(m,S)=>TRYB==="zaw"?"":`<div class="seg">${Object.entries(RYN).filter(([r])=>lamFor(m,r)).map(([r,[n]])=>`<button class="${r===S.rk?"on":""}" data-lset="rk" data-v="${r}">${n}</button>`).join("")}</div>`;
function zawBarInfo(m,S,j){const g=zawGracz(m,S);if(j==null)return"Najedź albo dotknij słupka, żeby zobaczyć mecz.";const r=g[1].filter(r=>r[ZST[S.zs][1]]!=null)[j];if(!r)return"";const x=r[ZST[S.zs][1]];
return`<b>${r[0]}</b> &middot; ${r[2]?"u siebie":"na wyjeździe"} z ${r[1]} &middot; ok. ${r[10]} min<br>${ZST[S.zs][0]}: <b>${x}</b> (${x>S.zlin?"powyżej":"poniżej"} ${S.zlin.toFixed(1)})`}
function zawHTML(m,S){const [imie,rows0]=zawGracz(m,S),i=ZST[S.zs][1],rows=rows0.filter(r=>r[i]!=null),v=rows.map(r=>r[i]),lam=sr(v),tr=v.filter(x=>x>S.zlin).length;
let p=.6*powyzej(S.zlin,lam)+.4*tr/v.length;{const zn={sh:[[1,"strzały 2+"]],sot:[[0,"celny strzał 1+"]],gol:[[0,"strzeli gola"]],as:[[0,"asysta"]],kar:[[0,"kartka"]],fc:[[0,"faule 1+"],[1,"faule 2+"]],fs:[[0,"faulowany 1+"],[1,"faulowany 2+"]],tk:[[0,"odbiory 1+"],[1,"odbiory 2+"]]}[S.zs]||[];
for(const [d,n] of zn){const L=d+.5;if(S.zlin<L)continue;const b=.6*powyzej(L,lam)+.4*v.filter(x=>x>L).length/v.length;p=S.zlin===L?Math.min(p,krzywa(b,NAU["zaw: "+n])):Math.min(p,p*krzywa(b,NAU["zaw: "+n])/(b||1))}}p=Math.min(.98,Math.max(.02,p));const q=1-p,k=parseFloat(String(S.kurs).replace(",",".")),kq=parseFloat(String(S.kursq).replace(",","."));
const ev=k>1?p*k-1:null,evq=kq>1?q*kq-1:null;
const vb=e=>e==null?"":`<span class="${e>0?"valb":"m"}">${e>0?`VALUE +${(e*100).toFixed(0)}%`:`bez value (${(e*100).toFixed(0)}%)`}</span>`;
const opcje=["H","A"].map(st=>(m.lab.zaw[st]||[]).length?`<optgroup label="${st==="H"?m.h:m.g}">${m.lab.zaw[st].map((g,j)=>`<option value="${st}|${j}"${S.zp[0]===st&&S.zp[1]===j?" selected":""}>${g[0]}</option>`).join("")}</optgroup>`:"").join("");
const mx=Math.max(S.zlin+2,...v),druz=S.zp[0]==="H"?m.h:m.g;
return`${segRyn(m,S)}<select class="zsel" data-zsel aria-label="Zawodnik">${opcje}</select>
<div class="seg male">${zstDost(m,S).map(([k_,[n]])=>`<button class="${k_===S.zs?"on":""}" data-zset="st" data-v="${k_}">${n}</button>`).join("")}</div>
<div class="linia"><button data-zset="minus" aria-label="Zmniejsz linię">&minus;</button><span>${S.zlin.toFixed(1)}</span><button data-zset="plus" aria-label="Zwiększ linię">+</button></div>
<p class="m" style="text-align:center;margin:0">średnio ${lam.toFixed(1)} na mecz &middot; ${imie} (${druz}) &middot; zakłada, że zagra</p>
<div class="wyn"><div class="${p>=.5?"pow":""}"><b>${(p*100).toFixed(0)}%</b>powyżej ${S.zlin.toFixed(1)}<br><small>uczciwy kurs ${(1/p).toFixed(2)}</small></div>
<div class="${q>.5?"pow":""}"><b>${(q*100).toFixed(0)}%</b>poniżej ${S.zlin.toFixed(1)}<br><small>uczciwy kurs ${(1/q).toFixed(2)}</small></div></div>
<div class="kursl">Kurs u bukmachera: powyżej <input inputmode="decimal" data-lset="kurs" data-pole="kurs" value="${S.kurs}" placeholder="1.85"> ${vb(ev)}</div>
<div class="kursl" style="margin-top:-6px">poniżej <input inputmode="decimal" data-lset="kurs" data-pole="kursq" value="${S.kursq}" placeholder="1.95"> ${vb(evq)}</div>
<div class="hist"><div class="r"><span class="n">${imie}<br><small>ost. ${v.length}</small></span><div class="kropki">${rows.map((r,j)=>{const x=r[i];
return`<i class="${x>S.zlin?"t":""}${S.zbar===j?" wyb":""}" title="${r[0]} ${r[2]?"u siebie":"wyjazd"} z ${r[1]} · ${ZST[S.zs][0].toLowerCase()}: ${x}" style="height:${Math.max(6,x/mx*100)}%" data-zbar="${j}"></i>`}).join("")}
<div class="lin" style="bottom:${S.zlin/mx*100}%"></div></div><b>${tr}/${v.length}</b></div></div>
<div class="barinfo m">${zawBarInfo(m,S,S.zbar)}</div>`}
function labStan(m){const k=m.h+"|"+m.g+"|"+m.data;if(!LABST[k]){const rk=lamFor(m,"rozne")?"rozne":"gole";
const L0=lamFor(m,rk).l,l=(L0[0]+L0[1]);LABST[k]={rk,cel:"mecz",lin:Math.floor(l)+.5,kurs:"",kursq:"",bar:null}}return LABST[k]}
function barInfo(m,S,wb){wb=wb||S.bar;if(!wb)return"Najedź albo dotknij słupka, żeby zobaczyć mecz.";const [idx,j]=wb,rows=[m.lab.hh,m.lab.ha,m.lab.h2h][idx];
const swoja=idx===1?(S.cel==="a"||S.cel==="mecz"):(S.cel!=="a");const v=rows.map(r=>[r,wartosc(r,S.rk,S.cel,swoja)]).filter(z=>z[1]!=null)[j];
if(!v)return"Dotknij słupka, żeby zobaczyć mecz.";const r=v[0],i=RYN[S.rk][1],druz=idx===1?m.g:m.h,gole=r[2]?`${r[3]}:${r[4]}`:`${r[4]}:${r[3]}`;
return`<b>${r[0]}</b> &middot; ${r[2]?`${druz} &ndash; ${r[1]}`:`${r[1]} &ndash; ${druz}`} <b>${gole}</b><br>
${RYN[S.rk][0]}: ${druz} ${r[i]}, ${r[1]} ${r[i+1]} &rarr; liczone: <b>${v[1]}</b> (${v[1]>S.lin?"powyżej":"poniżej"} ${S.lin.toFixed(1)})`}
function wartosc(r,rk,cel,swoja){const i=RYN[rk][1],own=r[i],opp=r[i+1];if(own==null||opp==null)return null;
if(cel==="mecz")return own+opp;return swoja?own:opp}
function labHTML(m){const S0=labStan(m);if(TRYB==="zaw")return zawStart(m,S0)?zawHTML(m,S0):'<p class="m">Brak danych zawodników dla tego meczu.</p>';
if(S0.rk==="zaw")S0.rk=lamFor(m,"rozne")?"rozne":"gole";const S=labStan(m),LL=lamFor(m,S.rk),L1=LL.l,lamv=S.cel==="mecz"?L1[0]+L1[1]:L1[S.cel==="h"?0:1];
let p=powyzej(S.lin,lamv);const kat=RYN[S.rk][2];p=kalibruj(p,kat);const q=1-p,k=parseFloat(String(S.kurs).replace(",",".")),kq=parseFloat(String(S.kursq).replace(",","."));
const ev=k>1?p*k-1:null,evq=kq>1?q*kq-1:null;
const vb=e=>e==null?"":`<span class="${e>0?"valb":"m"}">${e>0?`VALUE +${(e*100).toFixed(0)}%`:`bez value (${(e*100).toFixed(0)}%)`}</span>`;
const kto={mecz:"Cały mecz",h:m.h,a:m.g};
const wiersze=[[m.h,"ost. "+m.lab.hh.length,m.lab.hh,S.cel!=="a"],[m.g,"ost. "+m.lab.ha.length,m.lab.ha,S.cel==="a"||S.cel==="mecz"],[ "H2H","5 sezonów",m.lab.h2h,S.cel!=="a"]];
const opis=S.cel==="mecz"?"suma obu drużyn":S.cel==="h"?`${m.h}: jego mecze / ile pozwalają rywale ${m.g}`:`${m.g}: jego mecze / ile pozwalają rywale ${m.h}`;
const pasek=(nazwa,pod,rows,swoja,idx)=>{const v=rows.map(r=>[r,wartosc(r,S.rk,S.cel,idx===1?(S.cel==="a"||S.cel==="mecz"):(S.cel!=="a"))]).filter(z=>z[1]!=null);
if(!v.length)return`<div class="r"><span class="n">${nazwa}<br><small>${pod}</small></span><span class="m">brak danych</span><b>-</b></div>`;
const mx=Math.max(S.lin+2,...v.map(z=>z[1])),tr=v.filter(z=>z[1]>S.lin).length;
return`<div class="r"><span class="n">${nazwa}<br><small>${pod}</small></span><div class="kropki">${v.map(([r,x],j)=>
`<i class="${x>S.lin?"t":""}${S.bar&&S.bar[0]===idx&&S.bar[1]===j?" wyb":""}" title="${r[0]} ${r[2]?(idx===1?m.g:m.h)+" – "+r[1]:r[1]+" – "+(idx===1?m.g:m.h)} ${r[2]?r[3]+":"+r[4]:r[4]+":"+r[3]} · ${RYN[S.rk][0].toLowerCase()}: ${x}" style="height:${Math.max(6,x/mx*100)}%" data-bar="${idx}|${j}"></i>`).join("")}
<div class="lin" style="bottom:${S.lin/mx*100}%"></div></div><b>${tr}/${v.length}</b></div>`};
return`${segRyn(m,S)}
<div class="seg male">${Object.entries(kto).map(([c,n])=>`<button class="${c===S.cel?"on":""}" data-lset="cel" data-v="${c}">${n}</button>`).join("")}</div>
<div class="linia"><button data-lset="minus" aria-label="Zmniejsz linię">&minus;</button><span>${S.lin.toFixed(1)}</span><button data-lset="plus" aria-label="Zwiększ linię">+</button></div>
<p class="m" style="text-align:center;margin:0">oczekiwane: ${lamv.toFixed(1)} &middot; ${opis}</p>
${LL.est?`<p class="m" style="text-align:center;margin:4px 0 0">&#x2139;&#xFE0F; szacunek tylko z historii ${m.lab.hh.length?m.h:m.g} &mdash; drugiej drużyny nie ma w danych</p>`:""}
<div class="wyn"><div class="${p>=.5?"pow":""}"><b>${(p*100).toFixed(0)}%</b>powyżej ${S.lin.toFixed(1)}<br><small>uczciwy kurs ${(1/p).toFixed(2)}</small></div>
<div class="${q>.5?"pow":""}"><b>${(q*100).toFixed(0)}%</b>poniżej ${S.lin.toFixed(1)}<br><small>uczciwy kurs ${(1/q).toFixed(2)}</small></div></div>
<div class="kursl">Kurs u bukmachera: powyżej <input inputmode="decimal" data-lset="kurs" data-pole="kurs" value="${S.kurs}" placeholder="1.85"> ${vb(ev)}</div>
<div class="kursl" style="margin-top:-6px">poniżej <input inputmode="decimal" data-lset="kurs" data-pole="kursq" value="${S.kursq}" placeholder="1.95"> ${vb(evq)}</div>
<div class="hist">${pasek(m.h,"ost. "+m.lab.hh.length,m.lab.hh,true,0)}${pasek(m.g,"ost. "+m.lab.ha.length,m.lab.ha,true,1)}${pasek("H2H","5 sezonów",m.lab.h2h,true,2)}</div>
<div class="barinfo m">${barInfo(m,S)}</div>`}
lista.addEventListener("click",e=>{
const lo=e.target.closest("[data-liveopen]");if(lo){const k=lo.dataset.liveopen,box=lo.parentElement.querySelector("[data-live]");
if(LIVEOTW.has(k)){LIVEOTW.delete(k);box.classList.add("panel-ukryty")}else{LIVEOTW.add(k);box.innerHTML=liveHTML(mByKey(k));box.classList.remove("panel-ukryty")}return}
const lb=e.target.closest("[data-lv]");if(lb){const box=lb.closest("[data-live]"),m=mByKey(box.dataset.live),S=liveStan(m),t=lb.dataset.lv;
if(t==="rk"||t==="cel"){S[t]=lb.dataset.v;S.reczna=false;const {cur,lam}=liveLicz(m,S);S.lin=Math.max(.5,Math.floor(cur+lam)+.5)}
else if(t==="minus"){S.lin=Math.max(.5,S.lin-1);S.reczna=true}else{S.lin+=1;S.reczna=true}box.innerHTML=liveHTML(m);return}
const to=e.target.closest("[data-tabopen]");if(to){const k=to.dataset.tabopen,box=to.parentElement.querySelector("[data-ztab]");
if(TABOTW.has(k)){TABOTW.delete(k);box.classList.add("panel-ukryty")}else{TABOTW.add(k);box.innerHTML=tabHTML(mByKey(k));box.classList.remove("panel-ukryty")}return}
const tb=e.target.closest("[data-tset]");if(tb){const box=tb.closest("[data-ztab]"),m=mByKey(box.dataset.ztab),S=TABST[box.dataset.ztab];
if(tb.dataset.tset==="st")S.st=tb.dataset.v;else if(tb.dataset.tset==="zs"){S.zs=tb.dataset.v;S.lin=.5}else if(tb.dataset.tset==="minus")S.lin=Math.max(.5,S.lin-1);else S.lin+=1;
box.innerHTML=tabHTML(m);return}
const o=e.target.closest("[data-labopen]");if(o){const k=o.dataset.labopen,box=o.parentElement.querySelector("[data-lab]");
if(LABOTW.has(k)){LABOTW.delete(k);box.classList.add("panel-ukryty")}else{LABOTW.add(k);box.innerHTML=labHTML(mByKey(k));box.classList.remove("panel-ukryty")}return}
const b=e.target.closest("[data-lset]");if(b&&b.dataset.lset!=="kurs"){const box=b.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
S.bar=null;S.zbar=null;if(b.dataset.lset==="rk"&&b.dataset.v==="zaw"){S.rk="zaw";zawStart(m,S)}
else if(b.dataset.lset==="rk"){S.rk=b.dataset.v;const L=lamFor(m,S.rk).l;S.lin=Math.floor(S.cel==="mecz"?L[0]+L[1]:L[S.cel==="h"?0:1])+.5}
else if(b.dataset.lset==="cel"){S.cel=b.dataset.v;const L=lamFor(m,S.rk).l;S.lin=Math.floor(S.cel==="mecz"?L[0]+L[1]:L[S.cel==="h"?0:1])+.5}
else if(b.dataset.lset==="minus")S.lin=Math.max(.5,S.lin-1);else if(b.dataset.lset==="plus")S.lin+=1;
box.innerHTML=labHTML(m);return}
const zb=e.target.closest("[data-zset],[data-zbar]");if(zb){const box=zb.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
if(zb.dataset.zbar!=null)S.zbar=+zb.dataset.zbar;else if(zb.dataset.zset==="st"){S.zs=zb.dataset.v;S.zbar=null;zawLinia(m,S)}
else if(zb.dataset.zset==="minus")S.zlin=Math.max(.5,S.zlin-1);else S.zlin+=1;box.innerHTML=labHTML(m);return}
const bar=e.target.closest("[data-bar]");if(bar){const box=bar.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
S.bar=bar.dataset.bar.split("|").map(Number);box.innerHTML=labHTML(m)}});
lista.addEventListener("change",e=>{const z=e.target.closest("[data-zsel]");if(!z)return;const box=z.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
const [st,j]=z.value.split("|");S.zp=[st,+j];S.zbar=null;zawLinia(m,S);box.innerHTML=labHTML(m)});
lista.addEventListener("mouseover",e=>{const zb=e.target.closest("[data-zbar]");if(zb){const box=zb.closest("[data-lab]"),m=mByKey(box.dataset.lab);
box.querySelector(".barinfo").innerHTML=zawBarInfo(m,labStan(m),+zb.dataset.zbar);return}});
lista.addEventListener("mouseout",e=>{const zb=e.target.closest("[data-zbar]");if(zb){const box=zb.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
box.querySelector(".barinfo").innerHTML=zawBarInfo(m,S,S.zbar)}});
lista.addEventListener("mouseover",e=>{const bar=e.target.closest("[data-bar]");if(!bar)return;
const box=bar.closest("[data-lab]"),m=mByKey(box.dataset.lab),S=labStan(m);
box.querySelector(".barinfo").innerHTML=barInfo(m,S,bar.dataset.bar.split("|").map(Number))});
lista.addEventListener("mouseout",e=>{const bar=e.target.closest("[data-bar]");if(!bar)return;
const box=bar.closest("[data-lab]"),m=mByKey(box.dataset.lab);box.querySelector(".barinfo").innerHTML=barInfo(m,labStan(m))});
lista.addEventListener("input",e=>{const lv=e.target.closest("[data-lvin]");if(lv){const box=lv.closest("[data-live]"),m=mByKey(box.dataset.live),S=liveStan(m);
S[lv.dataset.lvin]=lv.value;if(!S.reczna&&!lv.dataset.lvin.startsWith("kurs")){const {cur,lam}=liveLicz(m,S);S.lin=Math.max(.5,Math.floor(cur+lam)+.5);
box.querySelector(".linia span").textContent=S.lin.toFixed(1)}box.querySelector(".lvwyn").innerHTML=liveWyn(m,S);return}});
lista.addEventListener("input",e=>{const i=e.target.closest('[data-lset="kurs"]');if(!i)return;const box=i.closest("[data-lab]"),m=mByKey(box.dataset.lab);
const pole=i.dataset.pole||"kurs";labStan(m)[pole]=i.value;const pos=i.selectionStart;box.innerHTML=labHTML(m);const n=box.querySelector(`[data-pole="${pole}"]`);n.focus();try{n.setSelectionRange(pos,pos)}catch(x){}});
let ZWIN_DOM=innerWidth<=640;const PRZEL=new Set();
lista.addEventListener("click",e=>{
if(e.target.closest("#zwAll")){ZWIN_DOM=true;PRZEL.clear();rys();return}
if(e.target.closest("#rozAll")){ZWIN_DOM=false;PRZEL.clear();rys();return}
const top=e.target.closest(".top");if(!top||e.target.closest("button,a,input"))return;
const k=top.parentElement.dataset.mk;if(!k)return;PRZEL.has(k)?PRZEL.delete(k):PRZEL.add(k);
const zw=ZWIN_DOM!==PRZEL.has(k);top.parentElement.classList.toggle("zw",zw);top.querySelector(".strz").innerHTML=zw?"&#9656;":"&#9662;"});
if(location.hostname==="localhost"||location.hostname==="127.0.0.1")setTimeout(()=>location.reload(),15*60*1000);
for(const e of [min,minf,val,szukaj,sort,razem,kat,liga])e.addEventListener("input",rys);wczytaj();rys();kupon();generuj();
if(innerWidth<=640){vb.open=false;gen.open=false}
// zwijany pasek filtrów (stan zapamiętany w przeglądarce)
(()=>{let zw;try{zw=localStorage.getItem("filtryZw")}catch(e){}zw=zw==null?innerWidth<=640:zw==="1";
const ustaw=z=>{filtrBox.classList.toggle("zw",z);filtrTog.setAttribute("aria-expanded",!z);try{localStorage.setItem("filtryZw",z?"1":"0")}catch(e){}};
ustaw(zw);filtrTog.addEventListener("click",()=>ustaw(!filtrBox.classList.contains("zw")));
const info=()=>{const c=[];const ch=chipy.querySelector(".chip.on");if(ch&&ch.dataset.rk)c.push(ch.textContent.trim());
const d=dni.querySelector(".chip.on");if(d&&d.dataset.dz)c.push(d.textContent.replace(/ *[(].*[)]/,"").trim());
if(typeof TYLKO_UL!=="undefined"&&TYLKO_UL)c.push("ulubione");if(liga.value)c.push(liga.value);if(+min.value!==60)c.push("min "+min.value+"%");
if(+minf.value)c.push("forma "+minf.value+"%");if(val.checked)c.push("tylko VALUE");if(kat.value)c.push(kat.options[kat.selectedIndex].text);if(szukaj.value)c.push("„"+szukaj.value+"”");
filtrInfo.textContent=c.length?c.join(" · "):"wszystkie mecze i typy"};
["click","input","change"].forEach(ev=>document.addEventListener(ev,()=>setTimeout(info,0)));info()})();
if("serviceWorker" in navigator&&location.protocol.startsWith("http"))navigator.serviceWorker.register("sw.js").catch(()=>{});
const VAPID=__VAPID__;
const b64=s=>{const p="=".repeat((4-s.length%4)%4),r=atob((s+p).replace(/-/g,"+").replace(/_/g,"/"));return Uint8Array.from([...r].map(c=>c.charCodeAt(0)))};
dzwonek.onclick=async e=>{e.preventDefault();const P=pushpanel;P.style.display="block";
if(!VAPID){P.innerHTML="Powiadomienia nie są jeszcze gotowe - spróbuj po następnym odświeżeniu strony przez GitHuba.";return}
if(!("serviceWorker" in navigator)||!("PushManager" in window)){P.innerHTML="Ta przeglądarka nie obsługuje powiadomień. <b>iPhone:</b> najpierw dodaj stronę do ekranu początkowego (Udostępnij &rarr; Do ekranu początkowego) i otwórz ją z ikony. <b>Android:</b> użyj Chrome.";return}
try{P.innerHTML="Zezwól na powiadomienia w okienku przeglądarki...";
if(await Notification.requestPermission()!=="granted"){P.innerHTML="Powiadomienia zablokowane. Odblokuj je w ustawieniach strony w przeglądarce i spróbuj ponownie.";return}
const reg=await navigator.serviceWorker.register("sw.js");await navigator.serviceWorker.ready;
let sub=await reg.pushManager.getSubscription();
if(sub&&sub.options&&sub.options.applicationServerKey){const k=new Uint8Array(sub.options.applicationServerKey);const v=b64(VAPID);if(k.length!==v.length||k.some((x,i)=>x!==v[i])){await sub.unsubscribe();sub=null}}
if(!sub)sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:b64(VAPID)});
const kod=JSON.stringify(sub);
P.innerHTML=`<b>Ostatni krok:</b> skopiuj ten kod i dodaj go na GitHubie jako sekret <b>PUSH_SUB</b>
(Settings &rarr; Secrets and variables &rarr; Actions &rarr; New repository secret). Raz wystarczy.
<textarea id="pushkod" readonly style="width:100%;height:90px;margin:8px 0;font-size:11px">${kod}</textarea>
<button class="kbt" id="pushkopiuj">Kopiuj kod</button>`;
pushkopiuj.onclick=()=>{pushkod.select();(navigator.clipboard?navigator.clipboard.writeText(kod):Promise.reject()).then(()=>pushkopiuj.textContent="Skopiowano!",()=>document.execCommand("copy"))};
}catch(err){P.innerHTML="Nie udało się włączyć powiadomień: "+err}};
</script></body></html>"""


def zapisz_html(sciezka, mecze, n_forma, otworz=True, odswiez_url="", vapid_pub=""):
    import json
    import os
    import webbrowser
    strona = (STRONA.replace("__JSON__", json.dumps(mecze, ensure_ascii=False))
              .replace("__DATA__", datetime.now().strftime("%d.%m.%Y %H:%M"))
              .replace("__N__", str(n_forma)).replace("__PWA__", PWA_HEAD)
              .replace("__VAPID__", json.dumps(vapid_pub))
              .replace("__STAN__", json.dumps(STAN_DANYCH, ensure_ascii=False))
              .replace("__KAL__", json.dumps(KALIBRACJA)).replace("__NAU__", json.dumps(NAUKA))
              .replace("__SPEC__", json.dumps(SPECJALNE, ensure_ascii=False))
              .replace("__BT__", '<a class="tab" href="backtest.html">Backtest</a>'
                       if os.path.exists(os.path.join(os.path.dirname(sciezka) or ".", "backtest.html")) else "")
              )
    with open(sciezka, "w", encoding="utf-8") as f:
        f.write(strona)
    try:
        zapisz_pwa(os.path.dirname(sciezka) or ".")
    except Exception as e:
        print(f"PWA: {e}")
    print(f"\nZapisano stronę: {sciezka}")
    if otworz:
        try:
            webbrowser.open("file://" + os.path.abspath(sciezka))
        except Exception:
            pass


# ---------- Excel z kolorami ----------
def zapisz_xlsx(sciezka, wiersze):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import PatternFill, Font, Alignment
        from openpyxl.utils import get_column_letter
    except ImportError:
        print("\nBrak biblioteki openpyxl. Wpisz w cmd:  pip install openpyxl  i uruchom ponownie.")
        return
    def f(x):
        try:
            return float(str(x).replace(",", "."))
        except ValueError:
            return None
    # progi kolorów (prawdopodobieństwo %)
    kolory = [(80, "00B050", "FFFFFF"),   # ciemnozielony
              (70, "92D050", "000000"),   # jasnozielony
              (60, "FFEB84", "000000"),   # żółty
              (0, "F8CBAD", "000000")]    # pomarańczowy
    wb = Workbook()
    ws = wb.active
    ws.title = "Prognozy"
    nag = ["Liga", "Data", "Godzina", "Gospodarz", "Gość", "Typ", "Prawd. %",
           "Uczciwy kurs", "Kurs rynku", "Value", "Forma gosp.", "Forma gościa", "H2H"]
    ws.append(nag)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(horizontal="center")
    for w in wiersze:
        rz = w[:6] + [f(w[6]), f(w[7]), f(w[8]), w[9]] + w[10:13]
        ws.append(rz)
        r = ws.max_row
        for col in (11, 12, 13):
            v = ws.cell(r, col).value
            ws.cell(r, col).alignment = Alignment(horizontal="center")
            if v and "/" in v:
                tr, n = map(int, v.split("/"))
                if n:
                    q = tr / n
                    tlo = "00B050" if q >= .8 else "92D050" if q >= .6 else "FFEB84" if q >= .4 else "F8CBAD"
                    ws.cell(r, col).fill = PatternFill("solid", fgColor=tlo)
        p = rz[6] or 0
        for prog, tlo, czcionka in kolory:
            if p >= prog:
                for col in (6, 7, 8):
                    ws.cell(r, col).fill = PatternFill("solid", fgColor=tlo)
                    ws.cell(r, col).font = Font(color=czcionka, bold=(prog == 80))
                break
        if rz[9] == "TAK":
            for col in (9, 10):
                ws.cell(r, col).fill = PatternFill("solid", fgColor="FFD700")
                ws.cell(r, col).font = Font(bold=True)
        ws.cell(r, 7).number_format = "0.0"
        ws.cell(r, 8).number_format = "0.00"
        ws.cell(r, 9).number_format = "0.00"
    for i, szer in enumerate([16, 11, 8, 20, 20, 24, 9, 12, 11, 8, 12, 12, 9], 1):
        ws.column_dimensions[get_column_letter(i)].width = szer
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    # legenda
    ws2 = wb.create_sheet("Legenda")
    for opis, tlo in (("80% i więcej - bardzo mocny typ", "00B050"), ("70-80% - mocny typ", "92D050"),
                      ("60-70% - średni typ", "FFEB84"), ("poniżej 60% - ryzykowny", "F8CBAD"),
                      ("VALUE - kurs wyższy niż wynika ze statystyk", "FFD700"),
                      ("Forma/H2H: ile razy typ wszedł, np. 8/10", "FFFFFF")):
        ws2.append([opis])
        ws2.cell(ws2.max_row, 1).fill = PatternFill("solid", fgColor=tlo)
    ws2.column_dimensions["A"].width = 48
    wb.save(sciezka)
    print(f"\nZapisano kolorowy plik: {sciezka}")


# ---------- tryb serwera ----------
def serwer(a):
    import threading
    import time
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    a.html = a.html or "prognozy.html"
    blokada = threading.Lock()

    def odswiez():
        with blokada:
            print(f"\n[{datetime.now():%H:%M}] Pobieram dane...")
            try:
                uruchom(a, otworz=False)
                return True
            except Exception as e:
                print(f"Błąd: {e}")
                return False

    def petla():
        while True:
            time.sleep(a.co_ile * 3600)
            odswiez()

    class H(BaseHTTPRequestHandler):
        def _wyslij(self, kod, tresc, typ):
            self.send_response(kod)
            self.send_header("Content-Type", typ)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(tresc)

        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/index.html"):
                try:
                    with open(a.html, "rb") as f:
                        self._wyslij(200, f.read(), "text/html; charset=utf-8")
                except FileNotFoundError:
                    self._wyslij(503, "Strona jeszcze się generuje, odśwież za chwilę.".encode(), "text/plain; charset=utf-8")
            else:
                self._wyslij(404, b"", "text/plain")

        def do_POST(self):
            if self.path == "/odswiez":
                ok = odswiez()
                self._wyslij(200 if ok else 500, b"ok" if ok else b"blad", "text/plain")
            else:
                self._wyslij(404, b"", "text/plain")

        def log_message(self, *args):
            pass

    odswiez()
    threading.Thread(target=petla, daemon=True).start()
    adres = f"http://localhost:{a.port}"
    print(f"\nStrona działa: {adres}  (dane co {a.co_ile:g} h, przycisk Odśwież na stronie)")
    print("Nie zamykaj tego okna. Zatrzymanie: Ctrl+C.")
    try:
        webbrowser.open(adres)
    except Exception:
        pass
    try:
        ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()
    except KeyboardInterrupt:
        print("Zatrzymano.")


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser(description="Prognozy: bramki, kartki, rożne")
    ap.add_argument("--ligi", default=DOMYSLNE_LIGI)
    ap.add_argument("--min-proc", type=float, default=65, help="pokaż typy z prawd. >= X%%")
    ap.add_argument("--max-proc", type=float, default=95, help="ukryj typy oczywiste > X%%")
    ap.add_argument("--dni", type=int, default=7, help="mecze z najbliższych N dni")
    ap.add_argument("--csv")
    ap.add_argument("--xlsx", help="kolorowy plik Excela, np. prognozy.xlsx (wymaga: pip install openpyxl)")
    ap.add_argument("--html", help="strona z wynikami, np. prognozy.html (otwiera się w przeglądarce)")
    ap.add_argument("--z-rozegranymi", action="store_true",
                    help="pokazuj też dzisiejsze mecze, które już się zaczęły")
    ap.add_argument("--serwer", action="store_true",
                    help="tryb strony z przyciskiem Odśwież i automatycznym pobieraniem")
    ap.add_argument("--co-ile", type=float, default=3, help="co ile godzin pobierać dane (tryb --serwer)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--odswiez-url", default="", help="link przycisku Odśwież na stronie w internecie")
    ap.add_argument("--nie-otwieraj", action="store_true", help="nie otwieraj przeglądarki")
    ap.add_argument("--odds-key", default=os.environ.get("ODDS_API_KEY"),
                    help="klucz The Odds API: prawdziwe kursy bukmacherów do value betów")
    ap.add_argument("--kursy-co", type=float, default=24, help="co ile godzin pobierać kursy (oszczędza limit)")
    ap.add_argument("--af-key", default=os.environ.get("APIFOOTBALL_KEY"),
                    help="klucz API-Football: statystyki zawodników")
    ap.add_argument("--zaw-max", type=int, default=200, help="dla ilu meczów liczyć zawodników (limit 100 zapytań/dzień)")
    ap.add_argument("--value-prog", type=float, default=1.05, help="value bet gdy szansa x kurs > próg")
    ap.add_argument("--cache", default="cache_api.json", help="plik pamięci podręcznej API")
    ap.add_argument("--push-godzina", type=int, default=7, help="od której godziny wysłać poranne powiadomienie")
    ap.add_argument("--push-teraz", action="store_true", help="wyślij powiadomienie od razu (test)")
    ap.add_argument("--historia", default="historia.json", help="plik dziennika typów (do rozliczenia)")
    ap.add_argument("--backtest", type=int, default=0, help="sprawdź model na N ostatnich rozegranych meczach")
    ap.add_argument("--waga-modelu", type=float, default=0.5,
                    help="0-1: ile model, a ile kursy rynku przy golach (1 = tylko model)")
    ap.add_argument("--polowa", type=float, default=120, help="po ilu dniach mecz waży o połowę mniej (0 = wyłącz)")
    ap.add_argument("--rho", type=float, default=-0.08, help="poprawka na remisy/niskie wyniki (0 = wyłącz)")
    ap.add_argument("--bez-sedziego", action="store_true", help="nie uwzględniaj sędziego przy kartkach")
    ap.add_argument("--bez-kalibracji", action="store_true", help="nie poprawiaj procentów wynikami backtestu")
    ap.add_argument("--stary-model", action="store_true", help="model bez ulepszeń (do porównań)")
    ap.add_argument("--forma", type=int, default=10, help="ile ostatnich meczów do statystyk formy")
    ap.add_argument("--mecz", nargs=3, metavar=("LIGA", "GOSPODARZ", "GOŚĆ"))
    ap.add_argument("--dane", help="folder z lokalnymi plikami CSV (test/offline)")
    a = ap.parse_args()
    MODEL.update({"polowa": a.polowa or None, "rho": a.rho, "waga_modelu": a.waga_modelu,
                  "sedzia": not a.bez_sedziego, "kalibracja": not a.bez_kalibracji})
    if a.stary_model:
        MODEL.update(MODEL_STARY)
    if a.serwer:
        serwer(a)
        return
    uruchom(a)


def uruchom(a, otworz=True):

    import os
    sezony = kody_sezonow(5)
    wagi = [1.0, 0.4, 0.0, 0.0, 0.0]  # 0.0 = tylko do H2H
    ligi = [x.strip() for x in a.ligi.split(",") if x.strip()]
    if a.mecz:
        ligi = [a.mecz[0]]
    puchary = [k for k in ligi if k in PUCHARY]
    # ligi, z których potrzebujemy statystyk (puchary korzystają z lig krajowych)
    ligi_dane = [k for k in ligi if k not in PUCHARY]
    if puchary:
        ligi_dane += [k for k in LIGI_DLA_PUCHAROW if k not in ligi_dane]

    def laduj_tekst(url, lok):
        if a.dane:
            p = os.path.join(a.dane, lok)
            if not os.path.exists(p):
                return None
            with open(p, encoding="utf-8-sig") as f:
                return f.read()
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8-sig", errors="replace")

    def laduj_csv(url, lok):
        t = laduj_tekst(url, lok)
        return list(csv.DictReader(io.StringIO(t))) if t else []

    cache = Cache(a.cache)
    modele, surowe = {}, {}
    dzis = date.today()
    for kod in ligi_dane:
        mecze = []
        if kod in NOWE_LIGI:
            try:
                for w in laduj_csv(f"{BASE}/new/{kod}.csv", f"{kod}.csv"):
                    w = z_nowego_formatu(w)
                    if not w:
                        continue
                    dni = (dzis - data_meczu(w).date()).days
                    if dni > 1830:
                        continue
                    mecze.append((w, 1.0 if dni <= 365 else 0.4 if dni <= 730 else 0.0))
            except Exception as e:
                print(f"  {kod}: nie pobrano ({e})")
        else:
            for sez, waga in zip(sezony, wagi):
                try:
                    wiersze = [w for w in laduj_csv(f"{BASE}/mmz4281/{sez}/{kod}.csv", f"{kod}_{sez}.csv")
                               if w.get("HomeTeam")]
                    mecze += [(w, waga) for w in wiersze]
                except Exception as e:
                    print(f"  {kod} {sez}: nie pobrano ({e})")
        if kod in NOWE_LIGI and not a.dane and mecze:
            try:
                n_ = uzupelnij_z_espn(cache, kod, mecze)
                if n_:
                    print(f"  {NAZWY.get(kod, kod)}: rożne/kartki/strzały z ESPN dla {n_} meczów")
            except Exception as e:
                print(f"  {NAZWY.get(kod, kod)}: ESPN - błąd uzupełniania ({e})")
        modele[kod] = Liga(mecze, datetime.now(), MODEL["polowa"])
        surowe[kod] = mecze
        print(f"  {NAZWY.get(kod, kod)}: {len(mecze)} meczów w bazie")

    plik_kal = os.path.join(os.path.dirname(a.html or "") or ".", "kalibracja.json")
    if not a.backtest and os.path.exists(plik_kal):
        try:
            with open(plik_kal, encoding="utf-8") as f:
                KALIBRACJA.update({k: [tuple(x) for x in v] for k, v in json.load(f).items()})
        except Exception:
            pass
    if a.backtest:
        sciezka_bt = os.path.join(os.path.dirname(a.html or "") or ".", "backtest.html")
        try:
            backtest(a, surowe, sciezka_bt)
        except Exception as e:
            print(f"Backtest: błąd {e}")

    # indeks drużyn do pucharów: nazwa znormalizowana -> (kod ligi, nazwa w danych)
    indeks = {}
    for kod in LIGI_DLA_PUCHAROW:
        if kod in modele:
            for druz in modele[kod].dom:
                indeks.setdefault(normalizuj(druz), (kod, druz))

    # ---- terminarz ----
    terminarz = []
    if a.mecz:
        terminarz = [{"Div": a.mecz[0], "HomeTeam": a.mecz[1], "AwayTeam": a.mecz[2], "Date": "", "Time": ""}]
    else:
        try:
            for w in laduj_csv(f"{BASE}/fixtures.csv", "fixtures.csv"):
                if w.get("Div") in ligi:
                    terminarz.append(godzina_uk_na_pl(w))
        except Exception as e:
            print(f"  Terminarz lig: nie pobrano ({e})")
        if any(k in NOWE_LIGI for k in ligi):
            try:
                for w in laduj_csv(f"{BASE}/new_league_fixtures.csv", "new_league_fixtures.csv"):
                    kod = {v: k for k, v in NOWE_LIGI.items()}.get(w.get("Country", "").strip())
                    if kod in ligi:
                        w = z_nowego_formatu(w, fixtures=True)
                        w["Div"] = kod
                        terminarz.append(godzina_uk_na_pl(w))
            except Exception as e:
                print(f"  Terminarz Argentyna/Brazylia: nie pobrano ({e})")
        rok = int("20" + sezony[0][:2])
        # uzupełnienie terminarza lig (football-data publikuje go z opóźnieniem)
        juz = {(w["Div"], normalizuj(w["HomeTeam"]), normalizuj(w["AwayTeam"])) for w in terminarz}
        dodane = 0
        for kod in ligi:
            if kod not in TERMINARZ_FD or kod not in modele:
                continue
            idx = {normalizuj(d): d for d in modele[kod].dom}
            try:
                lista = terminarz_pucharu(laduj_tekst, f"{TERMINARZ_FD[kod]}-{rok}", kod)
            except Exception:
                continue
            reszta = []
            # jedna drużyna z bazy = jedna nazwa z terminarza (np. "Espanyol Barcelona" nie może stać się "Barcelona")
            mapa, grupy = {}, {}
            for nz in {x for w in lista for x in (w["HomeTeam"], w["AwayTeam"])}:
                k_ = znajdz(nz, idx)
                if k_:
                    mapa[nz] = k_
                    grupy.setdefault(k_, []).append(nz)
            import difflib
            for k_, nazwy in grupy.items():
                if len(nazwy) > 1:
                    najl = max(nazwy, key=lambda x: difflib.SequenceMatcher(None, normalizuj(x), k_).ratio())
                    for x in nazwy:
                        if x != najl:
                            mapa.pop(x, None)
            zajete = set(mapa.values())
            reszta_idx = {k_: v_ for k_, v_ in idx.items() if k_ not in zajete}
            for nz in {x for w in lista for x in (w["HomeTeam"], w["AwayTeam"])} - set(mapa):
                k_ = znajdz(nz, reszta_idx) if reszta_idx else None
                if k_:                                   # druga próba bez już zajętych drużyn
                    mapa[nz] = k_
                    reszta_idx.pop(k_, None)
            brak_ = sorted({x for w in lista for x in (w["HomeTeam"], w["AwayTeam"])} - set(mapa))
            for w in lista:
                kh, kg = mapa.get(w["HomeTeam"]), mapa.get(w["AwayTeam"])
                if not kh or not kg:
                    continue
                w["HomeTeam"], w["AwayTeam"] = idx[kh], idx[kg]
                reszta.append((w["HomeTeam"], w["AwayTeam"]))
                k = (kod, normalizuj(w["HomeTeam"]), normalizuj(w["AwayTeam"]))
                if k not in juz:
                    terminarz.append(w)
                    juz.add(k)
                    dodane += 1
            if kod not in PUCHARY and lista and len(reszta) < 0.8 * len(lista):
                print(f"  {NAZWY.get(kod, kod)}: symulacja pominięta - niedopasowane nazwy: {', '.join(brak_[:8])}")
            if kod not in PUCHARY and len(reszta) >= 0.8 * len(lista) and reszta:
                try:
                    sym = symuluj_sezon(kod, modele[kod], surowe[kod], reszta)
                    if sym:
                        SPECJALNE[kod] = sym
                        lider = max(sym["tab"], key=lambda r: r[5])
                        print(f"  {NAZWY.get(kod, kod)}: symulacja sezonu ({sym['pozostalo']} meczów) - "
                              f"faworyt do mistrza {lider[0]} {lider[5]}%")
                except Exception as e:
                    print(f"  {NAZWY.get(kod, kod)}: symulacja sezonu - błąd ({e})")
        if dodane:
            print(f"  Zapasowy terminarz: +{dodane} meczów")
        for kod in puchary:
            try:
                if kod in PUCHARY_KRAJOWE:
                    if not a.dane:
                        t_ = terminarz_espn(ESPN_LIGI[kod], kod, a.dni)
                        print(f"  {NAZWY[kod]}: {len(t_)} meczów w terminarzu (ESPN)")
                        terminarz += t_
                    continue
                slug = f"{PUCHARY[kod]}-{rok}"
                terminarz += terminarz_pucharu(laduj_tekst, slug, kod)
            except Exception as e:
                print(f"  {NAZWY[kod]}: nie pobrano terminarza ({e})")

        teraz = datetime.now()
        wybrane = []
        for w in terminarz:
            try:
                d = datetime.strptime(w["Date"], "%d/%m/%Y").date()
            except (KeyError, ValueError):
                continue
            if not (0 <= (d - dzis).days <= a.dni):
                continue
            if d == dzis and not a.z_rozegranymi and w.get("Time"):
                try:
                    start = datetime.combine(d, datetime.strptime(w["Time"], "%H:%M").time())
                    if start <= teraz:
                        continue
                except ValueError:
                    pass
            wybrane.append(w)
        terminarz = sorted(wybrane, key=lambda w: (datetime.strptime(w["Date"], "%d/%m/%Y"), w.get("Time", "")))

    kursy_api = {}
    if a.odds_key and terminarz:
        kursy_api = kursy_odds_api(a.odds_key, sorted({w["Div"] for w in terminarz}), cache, a.kursy_co)
    af = ApiFootball(a.af_key, cache) if a.af_key else None
    ile_zaw = 0
    ligi_dom = {}                                    # drużyna -> jej liga krajowa (do statystyk zawodników z pucharów)
    for kod_, mod_ in modele.items():
        if kod_ not in PUCHARY:
            for d_ in mod_.dom:
                ligi_dom.setdefault(d_, []).append(kod_)
    if af and terminarz:
        try:
            zbieraj_zawodnikow(af, terminarz, [d for kod in modele for d in modele[kod].dom])
        except Exception as e:
            print(f"  [zawodnicy] zbieranie: błąd {e}")
    # ---- dziennik typów: rozliczenie zakończonych meczów ----
    historia = wczytaj_historie(a.historia)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not historia and "/" in repo and not a.dane:
        # pamięć GitHuba wyczyszczona -> odtwarzamy bazę z kopii opublikowanej na stronie
        try:
            j, _ = pobierz_json(f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/historia.json")
            if isinstance(j, dict):
                historia = j
                print(f"Baza typów: odtworzona z kopii na stronie ({len(historia)} meczów)")
        except Exception as e:
            print(f"Baza typów: brak kopii na stronie ({e})")
    wyniki_fd = {}
    if historia:
        rok_fd = int("20" + sezony[0][:2])
        for kod in {e["kod"] for e in historia.values() if not e.get("koniec")}:
            slug = PUCHARY.get(kod) or TERMINARZ_FD.get(kod)
            if slug:
                wyniki_fd[kod] = wyniki_fixturedownload(laduj_tekst, f"{slug}-{rok_fd}")
        rozlicz_historie(historia, surowe, wyniki_fd, af, cache)
        try:
            napraw_strzaly(historia, surowe, cache)
        except Exception as e:
            print(f"  Naprawa rozliczeń strzałów: błąd ({e})")
    nauka = None
    if MODEL["kalibracja"]:
        try:
            nauka = ucz_sie(cache, historia)
        except Exception as e:
            print(f"  Nauka tygodniowa: błąd ({e})")
    wiersze_out, mecze_html = [], []
    for w in terminarz:
        kod = w["Div"]
        h_pokaz, g_pokaz = w["HomeTeam"].strip(), w["AwayTeam"].strip()
        if kod in PUCHARY:
            pop = lambda n: "Paris SG" if normalizuj(n) == "paris" else n
            zh, zg = indeks.get(znajdz(pop(h_pokaz), indeks)), indeks.get(znajdz(pop(g_pokaz), indeks))
            if not zh or not zg:
                # drużyna z ligi spoza bazy: gole i wynik liczone z kursów bukmacherów (bez rożnych/kartek)
                brak = h_pokaz if not zh else g_pokaz
                try:
                    d_k = datetime.strptime(w.get("Date", ""), "%d/%m/%Y").date()
                except ValueError:
                    d_k = None
                k_r = dict(dopasuj_kursy(kursy_api, kod, h_pokaz, g_pokaz, d_k))
                lam_r = lambdy_rynku(k_r)
                if not lam_r:
                    print(f"\n{NAZWY[kod]} {h_pokaz} - {g_pokaz}: brak danych o {brak} i brak kursów - pomijam")
                    continue
                print(f"   [puchar] {h_pokaz} - {g_pokaz}: brak danych o {brak} -> prognoza z kursów bukmacherów")
                h = zh[1] if zh else h_pokaz
                g = zg[1] if zg else g_pokaz
                liga_h = modele[zh[0]] if zh else None
                liga_g = modele[zg[0]] if zg else None
                pr = {"lam_h": lam_r[0], "lam_a": lam_r[1], "h2h": [], "z_kursow": True}
            else:
                print(f"   [puchar] {h_pokaz} -> {zh[1]} ({zh[0]}), {g_pokaz} -> {zg[1]} ({zg[0]})")
                (kod_h, h), (kod_g, g) = zh, zg
                liga_h, liga_g = modele[kod_h], modele[kod_g]
                pr = liga_h.prognoza(h, g, liga_g, SILA.get(kod_h, 0.7), SILA.get(kod_g, 0.7))
        else:
            h, g = h_pokaz, g_pokaz
            liga_h = liga_g = modele.get(kod)
            pr = liga_h.prognoza(h, g, sedzia=(w.get("Referee") or "").strip() or None) if liga_h else None
        if not pr:
            print(f"\n{h_pokaz} - {g_pokaz}: za mało danych (sprawdź pisownię nazw drużyn)")
            continue
        kursy = {k: (v, "średnia rynku") for k, v in kursy_z_terminarza(w).items() if v}
        try:
            dzien = datetime.strptime(w.get("Date", ""), "%d/%m/%Y").date()
        except ValueError:
            dzien = None
        for k, v in dopasuj_kursy(kursy_api, kod, h_pokaz, g_pokaz, dzien).items():
            if k not in kursy or v[0] > kursy[k][0]:
                kursy[k] = v
        mieszaj_z_rynkiem(pr, kursy)
        t, wyniki = typy(pr)
        forma_h = ostatnie_mecze(liga_h, h, a.forma)
        forma_g = ostatnie_mecze(liga_g, g, a.forma)
        h2h_m = pr.get("h2h", [])[:10]
        _p = {n: kalibruj(p, "wynik") for n, p, _, _ in t if n in ("1 (gospodarz)", "X (remis)", "2 (gość)")}
        _s = sum(_p.values()) or 1
        p1x2 = [round(_p.get(n, 0) / _s * 100) for n in ("1 (gospodarz)", "X (remis)", "2 (gość)")]
        lab = {"lam": {"gole": [round(pr["lam_h"], 3), round(pr["lam_a"], 3)]},
               "hh": [wiersz_lab(x, h) for x in ostatnie_mecze(liga_h, h, 20)],
               "ha": [wiersz_lab(x, g) for x in ostatnie_mecze(liga_g, g, 20)],
               "h2h": [wiersz_lab(x, h) for x in pr.get("h2h", [])[:10]]}
        for co in ("rozne", "kartki", "strzaly", "celne", "faule"):
            if pr.get(co + "_h") is not None and pr.get(co + "_a") is not None:
                lab["lam"][co] = [round(pr[co + "_h"], 3), round(pr[co + "_a"], 3)]
        mecz_html = {"liga": NAZWY.get(kod, kod), "data": w.get("Date", ""), "godz": w.get("Time", ""), "p1x2": p1x2,
                     "lab": lab,
                     "h": h_pokaz, "g": g_pokaz, "lh": round(pr["lam_h"], 2), "la": round(pr["lam_a"], 2),
                     "kartki": round(pr["kartki"], 1) if pr.get("kartki") else None,
                     "rozne": round(pr["rozne"], 1) if pr.get("rozne") else None,
                     "sedzia": f'{pr["sedzia"][0]} (kartki x{pr["sedzia"][1]:.2f})' if pr.get("sedzia") else None,
                     "z_kursow": bool(pr.get("z_kursow")),
                     "wyniki": [f"{s} ({p*100:.0f}%)" for p, s in wyniki],
                     "h2h": [f'{x["HomeTeam"].strip()} {int(num(x,"FTHG"))}:{int(num(x,"FTAG"))} {x["AwayTeam"].strip()}'
                             for x in h2h_m[:5]],
                     "typy": []}
        mecze_html.append(mecz_html)
        naglowek = f"{NAZWY.get(kod, kod)} | {w.get('Date', '')} {w.get('Time', '')} | {h_pokaz} - {g_pokaz}"
        print(f"\n=== {naglowek}")
        info = f"   Oczekiwane gole {pr['lam_h']:.2f} : {pr['lam_a']:.2f}"
        if pr.get("kartki"):
            info += f" | kartki ~{pr['kartki']:.1f}"
        if pr.get("rozne"):
            info += f" | rożne ~{pr['rozne']:.1f}"
        if pr.get("sedzia"):
            info += f" | sędzia {pr['sedzia'][0]} (kartki x{pr['sedzia'][1]:.2f})"
        if pr.get("lam_model"):
            info += f" | model sam: {pr['lam_model'][0]:.2f}:{pr['lam_model'][1]:.2f}"
        print(info)
        print(pr.get("h2h_txt", "   H2H: brak bezpośrednich meczów w ostatnich 5 sezonach"))
        print("   Najczęstsze wyniki: " + ", ".join(f"{s} ({p*100:.0f}%)" for p, s in wyniki))
        print(f"   {'':6}  {'':<24} {'':<20} forma {h[:10]} / {g[:10]} (ost. {a.forma}) | H2H")
        for nazwa, p, klucz, spec in sorted(t, key=lambda x: -x[1]):
            kat = "gosp" if nazwa.startswith("Gospodarz:") else "gosc" if nazwa.startswith("Gość:") else "mecz"
            # typy drużynowe podpisane nazwą drużyny, np. "Arsenal: rożne powyżej 5.5"
            nazwa = nazwa.replace("Gospodarz:", f"{h_pokaz}:", 1).replace("Gość:", f"{g_pokaz}:", 1)
            rk = rynek_kat(spec)
            p0 = kalibruj(p, rk)
            p = naucz(p0, rk)
            proc = p * 100
            kurs_rynku, buk = kursy.get(klucz, (None, None)) if klucz else (None, None)
            jest_value = bool(kurs_rynku and p * kurs_rynku > a.value_prog and not pr.get("z_kursow"))
            if not (a.min_proc <= proc <= a.max_proc) and not jest_value:
                continue
            value = ""
            if kurs_rynku:
                value = f" | kurs {kurs_rynku:.2f}" + (" << VALUE" if jest_value else "")
            sh = skutecznosc(forma_h, h, spec)
            sg = skutecznosc(forma_g, g, spec, odwroc=True)
            s2 = skutecznosc(h2h_m, h, spec)
            txt = lambda s: f"{s[0]}/{s[1]}" if s[1] else "-"
            print(f"   {proc:5.1f}%  {nazwa:<24} uczciwy kurs {1/p:.2f}{value}"
                  f"   [{txt(sh)} | {txt(sg)} | H2H {txt(s2)}]")
            wiersze_out.append([NAZWY.get(kod, kod), w.get("Date", ""), w.get("Time", ""), h, g,
                                nazwa, f"{proc:.1f}".replace(".", ","), f"{1/p:.2f}".replace(".", ","),
                                f"{kurs_rynku:.2f}".replace(".", ",") if kurs_rynku else "",
                                "TAK" if jest_value else "", txt(sh), txt(sg), txt(s2)])
            mecz_html["typy"].append({"kat": kat, "rk": rk, "typ": nazwa, "p": round(proc, 1), "kurs": round(1 / p, 2),
                                      "rynek": kurs_rynku, "buk": None,   # nazw bukmacherów nie pokazujemy (strona jest publiczna)
                                      "value": jest_value, "spec": list(spec), "p0": round(p0, 4),
                                      "fh": list(sh), "fg": list(sg), "h2h": list(s2)})
        poprz = {t["typ"]: t for t in historia.get(f'{kod}|{w.get("Date", "")}|{h_pokaz}|{g_pokaz}', {}).get("typy", [])}
        for x in mecz_html["typy"]:
            k0 = (poprz.get(x["typ"]) or {}).get("k0") or (poprz.get(x["typ"]) or {}).get("kurs")
            if k0 and x.get("rynek") and abs(k0 - x["rynek"]) >= 0.01:
                x["k0"] = k0
        zaw = None
        if kod in ESPN_LIGI and not a.dane:
            try:
                zaw, zlab = zawodnicy_espn(cache, kod, w.get("Date"), h_pokaz, g_pokaz, pr["lam_h"], pr["lam_a"],
                                      {h_pokaz: ligi_dom.get(h, []), g_pokaz: ligi_dom.get(g, [])})
                kont = (zlab or {}).pop("kont", None)
                if kont and mecz_html.get("lab"):
                    mecz_html["lab"]["kont"] = kont
                if zlab and mecz_html.get("lab"):
                    mecz_html["lab"]["zaw"] = zlab
            except Exception as e:
                print(f"   [zawodnicy] ESPN: błąd {e}")
        if zaw is None and af and ile_zaw < a.zaw_max and not af.wyczerpane:
            ile_zaw += 1
            zaw = zawodnicy_meczu(af, w.get("Date"), h_pokaz, g_pokaz, pr["lam_h"], pr["lam_a"])
        if zaw:
            for x in zaw:
                print(f"   {x['p']:5.1f}%  {x['typ']}  seria {x['seria']} | ostatnie {x['ost']}")
            mecz_html["typy"] += zaw
        zapamietaj_typy(historia, kod, w, h, g, h_pokaz, g_pokaz, [
            {"typ": x["typ"], "p": round(x["p"] / 100, 4), "kurs": x["rynek"], "rk": x["rk"], "spec": x["spec"],
             "v": x["value"], "p0": x.get("p0", round(x["p"] / 100, 4))}
            for x in mecz_html["typy"] if x.get("spec")])

    if ESPN_ZAW["licznik"]:
        print(f"  [zawodnicy] ESPN: {ESPN_ZAW['licznik']} zapytań, w tym odbiory {ESPN_ZAW['odb']}/{ESPN_ZAW['odb_limit']} "
              f"(z pauzami; raz pobrane dane są zapamiętywane)")
    if os.environ.get("PUSH_SUB"):
        dzis_p = datetime.now().strftime("%Y-%m-%d")
        if a.push_teraz or (datetime.now().hour >= a.push_godzina and cache.get("push|wyslano") != dzis_p):
            repo = os.environ.get("GITHUB_REPOSITORY", "")
            url = os.environ.get("STRONA_URL") or (
                f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/" if "/" in repo else "")
            if wyslij_powiadomienia(cache, raport_powiadomienie(mecze_html, historia, url)):
                cache.set("push|wyslano", dzis_p)
    cache.zapisz()
    if a.html:
        try:
            zapisz_wyniki(historia, surowe, cache, os.path.join(os.path.dirname(a.html) or ".", "wyniki.json"))
        except Exception as e:
            print(f"Wyniki do kuponów: błąd ({e})")
    historia = zapisz_historie(historia, a.historia)
    if a.html:
        zapisz_rozliczenie(historia, os.path.join(os.path.dirname(a.html) or ".", "rozliczenie.html"))
        try:   # kopia bazy na stronie (zapas, gdyby pamięć GitHuba się wyczyściła)
            with open(os.path.join(os.path.dirname(a.html) or ".", "historia.json"), "w", encoding="utf-8") as f:
                json.dump(historia, f, ensure_ascii=False)
        except Exception:
            pass
    if af:
        print(f"\nAPI-Football: użyto {af.uzyte} zapytań w tym uruchomieniu")
    if a.html:
        import re
        bledy, widziane = [], set()
        for l in LOG:
            l2 = l.strip()
            if any(x in l2 for x in ("nie pobrano", "błąd", "Błąd", "API-Football: {", "nie wysłano")) and l2 not in widziane:
                widziane.add(l2)
                bledy.append(l2[:200])
        odds_left = None
        for l in LOG:
            m_ = re.search(r"zostało zapytań: (\d+)", l)
            if m_:
                odds_left = int(m_.group(1))
        zaw = None
        for l in LOG:
            m_ = re.search(r"z min\. 3 meczami w bazie: (\d+/\d+)", l)
            if m_:
                zaw = m_.group(1)
        ligi_n = {}
        for m in mecze_html:
            if m["typy"]:
                ligi_n[m["liga"]] = ligi_n.get(m["liga"], 0) + 1
        wcz = (datetime.now() - timedelta(days=1)).strftime("%d/%m/%Y")
        roz = [tp for e in historia.values() if e["data"] == wcz and "wynik" in e for tp in e["typy"] if tp.get("traf") is not None]
        STAN_DANYCH.update({
            "czas": datetime.now().strftime("%d.%m.%Y %H:%M"), "ligi": ligi_n, "odds_left": odds_left,
            "odds": any("Kursy " in l and "meczów" in l for l in LOG),
            "af_used": af.uzyte if af else None, "af_left": getattr(af, "pozostalo", None) if af else None,
            "zaw": zaw, "baza": sum(1 for e in historia.values() if "wynik" in e),
            "czeka": sum(1 for e in historia.values() if "wynik" not in e), "kal": bool(KALIBRACJA),
            "wczoraj": [sum(1 for t in roz if t["traf"]), len(roz)] if roz else None, "bledy": bledy[:15],
            "nauka": nauka})
        k_v = vapid_klucze(cache)
        zapisz_html(a.html, [m for m in mecze_html if m["typy"]], a.forma,
                    otworz and not a.nie_otwieraj, a.odswiez_url, k_v["pub"] if k_v else "")
        cache.zapisz()
    if a.xlsx:
        zapisz_xlsx(a.xlsx, wiersze_out)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            wr = csv.writer(f, delimiter=";")
            wr.writerow(["Liga", "Data", "Godzina", "Gospodarz", "Gość", "Typ", "Prawd. %",
                         "Uczciwy kurs", "Kurs rynku", "Value", "Forma gospodarza",
                         "Forma gościa", "H2H"])
            wr.writerows(wiersze_out)
        print(f"\nZapisano {len(wiersze_out)} typów do {a.csv} (otwórz w Excelu)")
    if not terminarz:
        print("\nBrak meczów w terminarzu dla tych lig w najbliższych dniach. Spróbuj --dni 14.")


if __name__ == "__main__":
    main()
