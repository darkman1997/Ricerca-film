#!/usr/bin/env python3
"""Bot Telegram per indicizzare video di un gruppo e ritrovarli per descrizione.

Solo libreria standard. Vedi README.md per configurazione e limiti.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
ESTENSIONI_VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
COMANDI = [
    {"command": "start", "description": "Avvia il bot e mostra come usarlo"},
    {"command": "cerca", "description": "Cerca un video per descrizione"},
    {"command": "cartelle", "description": "Sfoglia i video per cartella (topic)"},
    {"command": "serie", "description": "Cartelle delle serie, per stagione"},
    {"command": "continua", "description": "Riprendi le serie che stai guardando"},
    {"command": "preferiti", "description": "I tuoi film salvati da guardare dopo"},
    {"command": "ultimi", "description": "Mostra gli ultimi video indicizzati"},
    {"command": "quanti", "description": "Quanti video ci sono in archivio"},
    {"command": "aiuto", "description": "Mostra l'aiuto"},
]
SENZA_CARTELLA = "Senza cartella"
# Cartelle di destinazione dei vecchi record senza topic (Archivio
# storico, riclassificato al volo da cartella_storico). I nomi sono
# quelli veri dei topic, così i vecchi video finiscono nelle stesse
# cartelle dei nuovi. Le cartelle dedicate (Simpson, Gundam, ecc.)
# non vengono toccate né fuse (decisione di Francesco, 28/12/2026).
CARTELLA_FILM = "Film"
CARTELLA_SERIE = "Serie tv"
CARTELLA_CARTONI = "Cartoni"
CARTELLA_ANIME = "Anime ita"
CARTELLA_ANIME_SUB = "Anime sub ita"
CARTELLA_REALITY = "Reality documentari ❤️"
CARTELLA_DA_SISTEMARE = "Da sistemare"
# Cartelle topic da non mostrare in /cartelle (richiesta di Francesco).
CARTELLE_NASCOSTE = {"Link vari gruppi"}
# Marcatore import privato (lettore cronologia): un messaggio di testo
# "#cartella Serie tv" prima dei video importati dice al bot in quale
# cartella metterli, finché non arriva un altro marcatore.
_PATTERN_CARTELLA = re.compile(r"^#cartella\s+(.+)$", re.IGNORECASE)
# Marcatore nomi topic dal lettore: "#topic <gruppo_id> <thread_id> <nome>"
# comunica al bot il nome vero di un topic, così le cartelle provvisorie
# "Topic 167135" diventano "Film Horror" anche per i video già salvati.
_PATTERN_TOPIC = re.compile(r"^#topic\s+(-?\d+)\s+(\d+)\s+(.+)$", re.IGNORECASE)
# Nel gruppo il bot deve essere invisibile: il menu comandi esiste solo
# nelle chat private. Gli altri scope vengono ripuliti all'avvio, così
# sparisce anche un eventuale menu registrato in precedenza (scope di
# default) che compariva pure nei gruppi.
SCOPE_MENU_PRIVATO = {"type": "all_private_chats"}
SCOPE_DA_RIPULIRE = (
    {"type": "default"},
    {"type": "all_group_chats"},
    {"type": "all_chat_administrators"},
)


def imposta_menu_comandi(chiama) -> None:
    """Menu comandi solo in privato; niente menu nei gruppi.

    chiama(metodo, parametri) -> risultato Bot API (mockabile nei test).
    Ogni chiamata è indipendente: se una fallisce si continua con le altre.
    """
    for scope in SCOPE_DA_RIPULIRE:
        for lingua in (None, "it"):
            parametri = {"scope": scope}
            if lingua:
                parametri["language_code"] = lingua
            try:
                chiama("deleteMyCommands", parametri)
            except Exception as errore:
                print(f"deleteMyCommands {scope['type']}/{lingua}: {errore}")
    for lingua in (None, "it"):
        parametri = {"commands": COMANDI, "scope": SCOPE_MENU_PRIVATO}
        if lingua:
            parametri["language_code"] = lingua
        try:
            chiama("setMyCommands", parametri)
        except Exception as errore:
            print(f"setMyCommands privato/{lingua}: {errore}")


def _ids_da_env(nome: str) -> set[int]:
    valori = os.environ.get(nome, "")
    risultato: set[int] = set()
    for pezzo in re.split(r"[,\s]+", valori.strip()):
        if not pezzo:
            continue
        try:
            risultato.add(int(pezzo))
        except ValueError:
            raise ValueError(f"{nome} deve contenere solo ID numerici separati da virgola") from None
    return risultato


def normalizza(testo: str) -> str:
    """Minuscole, senza accenti, punteggiatura ridotta a spazi."""
    scomposto = unicodedata.normalize("NFKD", testo or "")
    senza_accenti = "".join(c for c in scomposto if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", senza_accenti.lower()).strip()


def prima_frase(testo: str) -> str:
    """Estrae la prima frase: fino a . ! ? … oppure a capo.

    I link vengono rimossi (non aiutano la ricerca e sporcano la caption);
    le emoji restano. Un punto tra due cifre (es. 1.5) non chiude la frase.
    """
    pulito = re.sub(r"https?://\S+|www\.\S+", " ", testo or "")
    pulito = pulito.strip()
    if not pulito:
        return ""
    # Episodio numerato con titolo ("1. Chuck vs. i servizi segreti"):
    # il punto dopo il numero NON chiude la frase, altrimenti resta "1.".
    numerato = episodio_con_titolo(pulito)
    if numerato:
        return numerato
    # Prima riga non vuota, se l'a capo arriva prima della punteggiatura.
    righe = [r.strip() for r in pulito.splitlines() if r.strip()]
    candidato = righe[0] if righe else ""
    # Il punto di un'abbreviazione (Dr. House, Ep. 1, Sig. Rossi) o di
    # un'iniziale non chiude la frase: altrimenti resta solo "Dr.".
    abbreviazioni = {"dr", "dott", "ep", "sig", "sigra", "prof", "mr",
                     "mrs", "ms", "st", "ing", "avv", "gen", "cap"}
    for match in re.finditer(r"[.!?…]+(?=\s|$)", candidato):
        prima = candidato[:match.start()]
        parola = re.search(r"([A-Za-zÀ-ÿ]+)$", prima)
        if (match.group().startswith(".") and parola
                and (parola.group(1).lower() in abbreviazioni
                     or len(parola.group(1)) == 1)):
            continue
        # "Suits Stagione 7 7. Completa rivelazione": il punto è
        # dell'episodio numerato, non fine frase.
        if match.group() == "." and re.search(r"\s\d{1,3}$", prima):
            continue
        candidato = candidato[:match.end()]
        break
    candidato = re.sub(r"\s+", " ", candidato).strip(" -–—|")
    return candidato[:300].strip()


def episodio_con_titolo(caption: str) -> str:
    """Caption "1. Chuck vs. i servizi segreti" -> la stessa, pulita.

    Riconosce solo la prima riga; il resto (trama ecc.) si scarta.
    Altrimenti stringa vuota.
    """
    righe = [r.strip() for r in (caption or "").splitlines() if r.strip()]
    if not righe:
        return ""
    match = re.match(r"^(\d{1,3})\.\s+(\S.*)$", righe[0])
    if not match:
        return ""
    titolo = re.sub(r"\s+", " ", match.group(2)).strip(" -–—|")
    if not titolo or not any(c.isalpha() for c in titolo):
        return ""
    return f"{int(match.group(1))}. {titolo}"[:200]


def estrai_trama(testo: str) -> str:
    """Trama breve da una scheda, max 400 caratteri.

    Formati visti: "TRAMA: ..." oppure paragrafo descrittivo dopo
    titolo/hashtag/anno/genere, senza etichetta.
    """
    testo = testo or ""
    match = re.search(r"(?i)\btrama\s*:\s*(.+)", testo, re.S)
    if match:
        trama = re.sub(r"\s+", " ", match.group(1)).strip()
        return trama[:400].strip()
    righe = [r.strip() for r in testo.splitlines() if r.strip()]
    utili = []
    for riga in righe[1:]:  # la prima è il titolo
        if riga.startswith("#"):
            continue
        if re.match(r"(?i)(anno|genere|stagione|durata|regia|cast)\s*:", riga):
            continue
        if re.fullmatch(r"(?i)stagione\s*\d+", riga):
            continue
        utili.append(re.sub(r"#[\wÀ-ÿ]+", "", riga).strip())
    trama = re.sub(r"\s+", " ", " ".join(u for u in utili if u)).strip()
    # Solo se è un vero paragrafo, non due parole di contorno.
    return trama[:400].strip() if len(trama) >= 60 else ""


def estrai_info_scheda(testo: str) -> str:
    """Anno e genere dalla scheda, es. "2015 · #horror #giallo"."""
    testo = testo or ""
    pezzi = []
    anno = re.search(r"(?i)\banno\s*:\s*(\d{4})", testo)
    if anno:
        pezzi.append(anno.group(1))
    genere = re.search(r"(?i)\bgenere\s*:\s*(.+)", testo)
    if genere:
        pezzi.append(re.sub(r"\s+", " ", genere.group(1)).strip())
    return " · ".join(pezzi)[:120]


def titolo_scheda(testo: str) -> str:
    """Titolo da una scheda: prima frase + stagione se dichiarata.

    Le schede serie spesso dicono "Chuck (2007)" in prima riga e
    "STAGIONE 2" più sotto: la stagione va nel titolo, altrimenti
    le stagioni si mescolano nella stessa cartella.
    """
    titolo = prima_frase(testo)
    if not titolo:
        return ""
    if not re.search(r"stagione\s*\d", titolo, re.IGNORECASE):
        match = re.search(r"\bstagione\s*(\d{1,2})\b", testo or "",
                          re.IGNORECASE)
        if match:
            titolo = f"{titolo} Stagione {int(match.group(1))}"
    return titolo[:300]


def _senza_anno(testo: str) -> str:
    return re.sub(r"\b(19|20)\d{2}\b", " ", normalizza(testo)).strip()


def scheda_compatibile(frase: str, titolo_scheda_: str) -> bool:
    """La scheda precedente appartiene a questo video?

    Senza questo controllo la locandina/trama dell'ultimo film
    inoltrato finiva attaccata al video successivo con caption
    propria (es. scheda "Caruso, zero in condotta" sul film
    "Hero (2002)").
    """
    a = _senza_anno(frase)
    b = _senza_anno(titolo_scheda_)
    if not a or not b:
        return False
    # "stagione N" nella scheda non deve bloccare gli episodi.
    b = re.sub(r"\bstagione \d{1,2}\b", " ", b).strip()
    if a == b or a.startswith(b + " ") or b.startswith(a + " "):
        return True
    episodio = analizza_episodio(frase)
    if episodio:
        serie = _senza_anno(episodio[0])
        if serie and (serie == b or serie.startswith(b + " ")
                      or b.startswith(serie + " ")):
            return True
    return False


# Caption che da sole non dicono il titolo, solo la puntata: negli anime
# la scheda foto dà il titolo della serie e i video hanno caption "1x01",
# "1x02", ... In quel caso si salva "<titolo scheda> 1x01".
_PATTERN_EPISODIO = (
    re.compile(r"^\d{1,2}x\d{1,3}$", re.IGNORECASE),
    re.compile(r"^s\d{1,2}e\d{1,3}$", re.IGNORECASE),
    re.compile(r"^(?:ep\.?|episodio|puntata)\s*\d{1,3}$", re.IGNORECASE),
    re.compile(r"^stagione\s*\d{1,2}\s*(?:ep\.?|episodio|puntata)\s*\d{1,3}$",
               re.IGNORECASE),
    re.compile(r"^\d{1,3}$"),
)


def etichetta_episodio(caption: str) -> str:
    """Se la caption è solo un'etichetta di episodio, la ritorna pulita.

    Esempi riconosciuti: 1x01, S01E02, Ep. 3, Episodio 3, puntata 3,
    un numero breve da solo. Altrimenti stringa vuota.
    """
    righe = [r.strip() for r in (caption or "").splitlines() if r.strip()]
    if not righe:
        return ""
    # Numeri con apici typo ("¹07" = 107, "09³" = 093): etichetta nuda.
    if re.fullmatch(r"[0-9⁰¹²³⁴⁵⁶⁷⁸⁹]+", righe[0]):
        righe[0] = righe[0].translate(str.maketrans(
            "⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789"))
    testo = re.sub(r"\s+", " ", righe[0]).strip(" -–—|⭐️*")
    # Emoji/decorazioni iniziali (🤖S2 E1..., #ep.1 #ova): via.
    testo = re.sub(r"^[^\wÀ-ÿ]+", "", testo).strip()
    # Decorazioni interne: "⭐STAGIONE 5⭐ 5x18 TITOLO".
    testo = re.sub(r"\s+", " ",
                   re.sub(r"[⭐🌟✨️]+", " ", testo)).strip()
    # "#Ep1 #S1 #SubIta" / "#Ep12 #ITA" / "#Ep3 #OVA #SubIta - Fine":
    # etichetta hashtag, la serie la dà la scheda precedente. Se dopo
    # il trattino c'è il nome serie non è un'etichetta nuda.
    match_hash = re.match(
        r"(?i)^(?:\w+\d*\s+#)?ep\.?\s*(\d{1,3}(?:[.,]\d)?)\s+(?:#s(\d{1,2})\s+)?"
        r"(?:#\w+\s*)+(?:[-–—]?\s*(.+))?$", testo)
    if match_hash:
        # Anche con testo dopo il trattino (titolo episodio o nome
        # serie): la scheda precedente dà la serie giusta.
        numero_hash = int(re.split(r"[.,]", match_hash.group(1))[0])
        if match_hash.group(2):
            return f"{int(match_hash.group(2))}x{numero_hash:02d}"
        return f"Episodio {numero_hash}"
    match_hash = re.match(r"(?i)^ep\.?\s*(\d{1,3})$", testo)
    if match_hash and (caption or "").strip().startswith("#"):
        return f"Episodio {int(match_hash.group(1))}"
    # "S4 E5 — titolo" / "S05E10 inglese" / "S01 E08": etichetta
    # stagione-episodio, la serie la dà la scheda precedente.
    match_se = re.match(
        r"(?i)^s(\d{1,2})\s*e(\d{1,3})(?:\s*(?:&|e|[-–—])\s*\d{1,3})?"
        r"(?:\s*[-–—:]\s*|\s+)?(\S.*)?$",
        testo)
    if match_se:
        etichetta = f"{int(match_se.group(1))}x{int(match_se.group(2)):02d}"
        resto = re.sub(r"[^\wÀ-ÿ\)]+$", "",
                       (match_se.group(3) or "").strip(" -–—|⭐️*"))
        if resto:
            etichetta += f" {resto}"
        return etichetta[:200]
    # "5 x 13 il diamante del giorno" / "5×13 titolo": etichetta con
    # spazi intorno alla x, la serie la dà la scheda precedente.
    match_x = re.match(
        r"^(\d{1,2})\s*[x×]\s*(\d{1,3})(?:\s+(\S.*)|([A-ZÀ-Þ].*))?$",
        testo, re.I)
    if match_x:
        etichetta = f"{int(match_x.group(1))}x{int(match_x.group(2)):02d}"
        resto_x = match_x.group(3) or match_x.group(4)
        if resto_x:
            etichetta += f" {resto_x}"
        return etichetta[:200]
    # "Ep. 1 sincronismo" / "Ep.3 finalmente": etichetta + titolo.
    match_ep = re.match(
        r"^(?:ep\.?|episodio|puntata)\s*(\d{1,3})x(\d{1,3})(?:\s+(\S.*))?$",
        testo, re.I)
    if match_ep:
        etichetta = f"{int(match_ep.group(1))}x{int(match_ep.group(2)):02d}"
        if match_ep.group(3):
            etichetta += f" {match_ep.group(3)}"
        return etichetta[:200]
    match_ep = re.match(
        r"^(?:ep\.?|episodio|puntata)\s*(\d{1,3})(?:[\s:\-–—.]+|(?=[A-ZÀ-Þ]))(\S.*)$", testo, re.I)
    if match_ep and not re.match(r"(?i)s\d+\b", match_ep.group(2)):
        return f"Episodio {int(match_ep.group(1))} {match_ep.group(2)}"[:200]
    # "Stagione 2 1x05" / "Stagione 1 - Episodio 5": solo etichetta.
    match_st = re.match(
        r"(?i)^stagione\s*(\d{1,2})[\s\-–—:]+(?:ep\.?|episodio|puntata)?\s*"
        r"(\d{1,3})(?:\s+(\S.*))?$", testo)
    if match_st and not re.match(r"(?i)\d+x\d+", testo.split()[-1]):
        etichetta = (f"Stagione {int(match_st.group(1))} "
                     f"Episodio {int(match_st.group(2))}")
        if match_st.group(3):
            etichetta += f" {match_st.group(3)}"
        return etichetta[:200]
    match_st = re.match(
        r"(?i)^stagione\s*(\d{1,2})[\s\-–—:]+\d{1,2}x(\d{1,3})(\s+\S.*)?$",
        testo)
    if match_st:
        etichetta = f"{int(match_st.group(1))}x{int(match_st.group(2)):02d}"
        if match_st.group(3):
            etichetta += match_st.group(3)
        return etichetta[:200]
    # "Stagione 3 ep.2- Titolo" / "Stagione 0 ep.1(le origini)" /
    # "Stagione 3 ep.12-13": etichetta nuda con stagione.
    match_st = re.match(
        r"(?i)^stagione\s*(\d{1,2})\s*(?:ep\.?|episodio|puntata)\s*"
        r"(\d{1,3})(?:\s*[-–—]\s*\d{1,3})?\s*[-–—:(]?\s*(\S.*)?$",
        testo)
    if match_st:
        etichetta = (f"Stagione {int(match_st.group(1))} "
                     f"Episodio {int(match_st.group(2))}")
        resto = (match_st.group(3) or "").strip(" -–—|()⭐️*")
        if resto and not re.match(r"(?i)tutti\b", resto):
            etichetta += f" {resto}"
        return etichetta[:200]
    # "Episodio 2 S2 (Episodio 26)": stagione dopo il numero.
    match_es = re.match(
        r"(?i)^(?:episodio|ep\.?)\s*(\d{1,3})\s+s(\d{1,2})\b.*$", testo)
    if match_es:
        return (f"Stagione {int(match_es.group(2))} "
                f"Episodio {int(match_es.group(1))}")
    # "🌟Stagione 01🌟 Stagione 1 ep.4": stagione ripetuta decorata.
    match_rep = re.match(
        r"(?i)^stagione\s*\d{1,2}\W+stagione\s*(\d{1,2})\s*"
        r"(?:ep\.?|episodio)\s*(\d{1,3})\b.*$", testo)
    if match_rep:
        return (f"Stagione {int(match_rep.group(1))} "
                f"Episodio {int(match_rep.group(2))}")
    # "Puntata ep 9" / "Stagione ep.9" / "Stagione 2 Stagione 2 ep.1".
    match_gen = re.match(
        r"(?i)^(?:puntata|stagione)(?:\s+\d{1,2})?\s+"
        r"(?:stagione\s+(\d{1,2})\s+)?(?:ep\.?|episodio)\s*(\d{1,3})\b.*$",
        testo)
    if match_gen:
        if match_gen.group(1):
            return (f"Stagione {int(match_gen.group(1))} "
                    f"Episodio {int(match_gen.group(2))}")
        return f"Episodio {int(match_gen.group(2))}"
    # "Serie 3 ep 12 1" / "Stagione 1 wp.11 Stagione 1 ep.12" /
    # "Stagione 1 episodio.": nome generico, serie dalla scheda.
    match_gen2 = re.match(
        r"(?i)^(?:serie|stagione|season)\s*(\d{1,2})\s+"
        r"(?:sub\s*ita\s+)?(?:ep\.?|episodio|puntata|wp\.?)\s*(\d{1,3})?\b\s*(\S.*)?$",
        testo)
    if match_gen2 and not match_gen2.group(2):
        # "Stagione 1 episodio.": numero assente nella caption.
        return f"Stagione {int(match_gen2.group(1))} Episodio"
    if match_gen2 and match_gen2.group(2):
        etichetta = (f"Stagione {int(match_gen2.group(1))} "
                     f"Episodio {int(match_gen2.group(2))}")
        resto = (match_gen2.group(3) or "").strip(" -–—|()⭐️*")
        # "Serie 3 ep 12 1": l'ultimo numero è la parte, tienilo.
        if resto and not re.match(r"(?i)stagione\b", resto):
            etichetta += f" {resto}"
        return etichetta[:200]
    # "07 - Titolo episodio" / "¹07 124": numero nudo, serie da scheda.
    match_nudo = re.match(r"^(\d{1,3})\s*[–—-]\s*(\S.*)$", testo)
    if match_nudo and not re.match(r"(?i)\d{4}\b", match_nudo.group(2)):
        return f"Episodio {int(match_nudo.group(1))} {match_nudo.group(2)}"[:200]
    match_sup = re.match(r"^¹\d{1,2}\s+(\d{1,3})$", testo)
    if match_sup:
        return f"Episodio {int(match_sup.group(1))}"
    # Pacchetti di episodi in un solo video: "Episodi 6, 7, 8 e 9",
    # "Episodi da 1 a 16", "Episodio 3,4,5 e 6", "7,8,9 e 10".
    if re.match(r"(?i)^episodi\s+(?:da\s+|dal\s+)?\d[\d,\s]*"
                r"(?:e\s*\d+|a\s*\d+|al\s*\d+)?\s*(?:\(fine\))?$", testo):
        return testo
    if re.match(r"(?i)^episodio\s+\d[\d,\s]*,\s*\d[\d,\s]*"
                r"(?:e\s*\d+)?\s*(?:\(fine\))?$", testo):
        return testo
    if re.match(r"^\d{1,3}(?:\s*,\s*\d{1,3})+(?:\s+e\s+\d{1,3})?"
                r"\s*(?:\(fine\))?$", testo, re.I):
        return testo
    # "23 e 24" / "1 e 2 puntata": pacchetto senza virgole.
    if re.match(r"(?i)^\d{1,3}\s+e\s+\d{1,3}(?:\s+puntata)?"
                r"\s*(?:\(fine\))?$", testo):
        return testo
    # "8." da solo e speciali decimali "17,5" / "7.5".
    if re.match(r"^\d{1,3}\.$", testo):
        return testo
    # "9. Vergogna": numero puntato + titolo episodio, serie dalla scheda.
    if re.match(r"^\d{1,3}\.\s+\S.*$", testo):
        return testo
    if re.match(r"^\d{1,3}[.,]\d{1,2}$", testo):
        return testo
    for pattern in _PATTERN_EPISODIO:
        if pattern.match(testo):
            # Caption su due righe "EPISODIO 1\nTitolo episodio":
            # l'etichetta include il titolo, la scheda dà la serie.
            if len(righe) > 1:
                seconda = re.sub(r"\s+", " ", righe[1]).strip(" -–—|")
                if (seconda and not seconda.startswith("#")
                        and not re.match(r"(?i)trama\b", seconda)):
                    return f"{testo} {seconda}"[:200]
            return testo
    return ""


# -- cartelle serie/stagione -------------------------------------------
# Dai titoli salvati ("After Life 1x04", "Chuck (2007) Stagione 2
# 1. Chuck vs. Mister Colt", "Walker Texas Ranger 6x04 ...") si ricava
# serie + stagione + numero, per raggruppare gli episodi in cartelle.
_PATTERN_SERIE = (
    # 01x01 - Serie - Titolo episodio (numero davanti)
    (re.compile(r"^(\d{1,2})x(\d{1,3})\s*[-–—]\s*(.+?)\s*[-–—]\s*(.+)$", re.I), "davanti"),
    # 06x11 - Vikings (numero davanti, solo nome serie)
    (re.compile(r"^(\d{1,2})x(\d{1,3})\s*[-–—]\s*(.+)$", re.I), "davanti"),
    # S2E1 - Serie [- Titolo]
    (re.compile(r"^s(\d{1,2})e(\d{1,3})\s*[-–—]\s*(.+?)(?:\s*[-–—]\s*(.+))?$", re.I), "davanti"),
    # Serie stagione 1 Ep.1 [titolo] / Serie stagione 1 episodio 1
    (re.compile(r"^(.+?)\s+stagione\s+(\d{1,2})\s+(?:ep\.?|episodio|puntata)\s*(\d{1,3})(?:\s+(.+))?$", re.I), True),
    # Serie-2 STAGIONE EP-3 / Serie (stagione 9)ep.11 / Gotham stagione
    # 3 ep.21-22 / Flor: Stagione 1 EP 4O (O al posto dello zero)
    (re.compile(r"^(.+?)[\s\-–—(:]+(?:(\d{1,2})\s+stagione|stagione\s*(\d{1,2}))[)\s\-–—:]*(?:ep\.?|episodio|puntata)?[-\s]*([0-9O]{1,3}(?:[.,]\d)?)(?:\s*[-–—]\s*\d{1,3})?(?:[\s\-–—:(]+(.+))?$", re.I), "stagione_ep"),
    # Serie - S1: EP.29: Titolo episodio
    (re.compile(r"^(.+?)\s*[-–—]\s*s(\d{1,2})\s*:\s*(?:ep\.?|episodio)\s*(\d{1,3})\s*[:\-–—]?\s*(.+)?$", re.I), True),
    # Serie Episodio 1x01Titolo (numero NxNN dopo "Episodio")
    (re.compile(r"^(.+?)\s+(?:episodio|ep\.?)\s*(\d{1,2})\s*[x×]\s*(\d{1,3})\s*(.+)?$", re.I), True),
    # Serie 1x04 [titolo] anche "Van Helsing.5x01", "Serie -1×14
    # titolo", "Gli Snorky 1x02b titolo", "SLASHER 1x03: titolo",
    # "Nino 1x12Titolo", serie numeriche "24 1x15" / "11.22.63 1x04"
    (re.compile(r"^(.+?)[\s.\-–—:]+(\d{1,2})\s*[x×]\s*(\d{1,3})[a-z]?(?:\s*[-–—:]\s*|\s+)?(.+)?$", re.I), True),
    # Serie S01E04 [titolo]
    (re.compile(r"^(.+?)(?:\s+|\.{2,}|!)s(\d{1,2})\s*e(\d{1,3})(?:\s*[-–—]\s*|\s+)?(.+)?$", re.I), True),
    # Serie [Stagione N] 1. Titolo episodio
    (re.compile(r"^(.+?)(?:\s+stagione\s+(\d{1,2}))?\s+(\d{1,3})\.\s+(.+)$", re.I), False),
    # Serie Episodio 1 S2 [(Episodio 25)]
    (re.compile(r"^(.+?)\s+(?:episodio|ep\.?)\s*(\d{1,3})\s+s(\d{1,2})\b.*$", re.I), "episodio_s"),
    # Serie Episodi 6, 7, 8 e 9 / Episodi da 1 a 16 (pacchetto)
    (re.compile(r"^(.+?)\s+episodi\s+((?:da\s+|dal\s+)?\d.*)$", re.I), "bundle"),
    # Serie (episodio 4) / Serie 5 Episodio Sub Ita
    (re.compile(r"^(.+?)\s*\(\s*(?:episodio|ep\.?)\s*(\d{1,3})\s*\)\s*(.+)?$", re.I), None),
    (re.compile(r"^(.+?)\s+(\d{1,3})\s+(?:episodio|puntata)\b\s*(.+)?$", re.I), None),
    # Serie Episodio 4 [titolo] (stagione ignota: 0)
    (re.compile(r"^(.+?)[\s\-–—.]+(?:episodio|ep\.?|puntata|lesson|lezione)[\s\-–—]*(\d{1,3})(?:\s*[-–—:.]+\s*|\s+)?(.+)?$", re.I), None),
    # Serie-N [– titolo] / N.Serie (numero episodio attaccato)
    (re.compile(r"^(.+?[A-Za-zÀ-ÿ])\s*-\s*(\d{1,3})(?:\s*[–—-]\s*(.+))?$", re.I), None),
    (re.compile(r"^(\d{1,3})\.([A-Za-zÀ-ÿ].*)$", re.I), "numero_serie"),
    # Titolo lungo (STAGIONE 1 EP.1) in coda
    (re.compile(r"^(.+?)\s*\(\s*stagione\s*(\d{1,2})\s*(?:ep\.?|episodio)\s*(\d{1,3})\s*\)\s*$", re.I), True),
    # The Ancient Magus' bride1x13 (serie attaccata al numero)
    (re.compile(r"^(.+?[a-zà-ÿ])(\d{1,2})\s*[x×]\s*(\d{1,3})(?:\s+(.+))?$", re.I), True),
    # devilman 1 puntata / Serie -21 puntata
    (re.compile(r"^(.+?)[\s\-–—]+(\d{1,3})\s+puntata\b\s*(.+)?$", re.I), None),
    # Serie 42 (numero finale: telenovele/anime lunghi; il gruppo
    # richiede almeno 5 episodi, vedi gruppi_serie)
    (re.compile(r"^(.+?)\s+(\d{1,3})$", re.I), "finale"),
)


def analizza_episodio(frase: str):
    """(serie, stagione, numero, etichetta) o None se non è un episodio."""
    testo = re.sub(r"\s+", " ", (frase or "")).strip(" ⭐️*")
    testo = re.sub(r"^[^\wÀ-ÿ]+", "", testo).strip()
    if not testo:
        return None
    # "#Ep6 #S1 #ITA - Duel Monsters": serie dopo il trattino.
    match_hash = re.match(
        r"(?i)^ep\.?\s*(\d{1,3})\s+(?:#s(\d{1,2})\s+)?"
        r"(?:#\w+\s*)+[-–—]\s*(.+)$", testo)
    if match_hash:
        serie = match_hash.group(3).strip(" -–—|")
        serie = re.sub(r"(?i)\s*[-–—]\s*\(?fine\)?$", "", serie).strip()
        if serie and serie.lower() not in ("fine", "(fine)") \
                and any(c.isalpha() for c in serie):
            stagione = int(match_hash.group(2) or 0)
            numero = int(match_hash.group(1))
            etichetta = (f"{stagione}x{numero:02d}" if stagione
                         else f"Episodio {numero}")
            return serie, stagione, numero, etichetta
    for pattern, con_stagione in _PATTERN_SERIE:
        match = pattern.match(testo)
        if not match:
            continue
        if con_stagione == "davanti":
            stagione, numero = int(match.group(1)), int(match.group(2))
            serie = match.group(3).strip(" -–—|")
            resto = ((match.group(4) if len(match.groups()) >= 4 else "")
                     or "").strip(" -–—|")
            if not serie or not any(c.isalnum() for c in serie):
                continue
            etichetta = f"{stagione}x{numero:02d}" + (f" {resto}" if resto else "")
            return serie, stagione, numero, etichetta[:120]
        serie = match.group(1).strip(" -–—|")
        if not serie or not any(c.isalnum() for c in serie):
            continue
        if con_stagione == "stagione_ep":
            stagione = int(match.group(2) or match.group(3))
            numero = int(re.split(r"[.,]", match.group(4))[0]
                         .replace("O", "0").replace("o", "0"))
            resto = (match.group(5) or "").strip(" -–—|()")
            etichetta = f"{stagione}x{numero:02d}" + (f" {resto}" if resto else "")
            return serie, stagione, numero, etichetta[:120]
        if con_stagione is True:
            stagione, numero, resto = (
                int(match.group(2)), int(match.group(3)),
                (match.group(4) if len(match.groups()) >= 4 else "") or "")
            etichetta = f"{stagione}x{numero:02d}" + (f" {resto}" if resto else "")
        elif con_stagione is False:
            stagione = int(match.group(2)) if match.group(2) else 1
            numero = int(match.group(3))
            etichetta = f"{numero}. {match.group(4)}"
        elif con_stagione == "episodio_s":
            stagione, numero = int(match.group(3)), int(match.group(2))
            etichetta = f"{stagione}x{numero:02d}"
        elif con_stagione == "bundle":
            stagione = 0
            numero = int(re.search(r"\d+", match.group(2)).group())
            etichetta = f"Episodi {match.group(2).strip()}"
        elif con_stagione == "numero_serie":
            serie = match.group(2).strip(" -–—|.")
            if not serie or not any(c.isalpha() for c in serie):
                continue
            stagione, numero = 0, int(match.group(1))
            etichetta = f"Episodio {numero}"
        elif con_stagione == "finale":
            stagione, numero = 0, int(match.group(2))
            etichetta = f"Episodio {numero}"
        else:
            stagione, numero, resto = 0, int(match.group(2)), match.group(3) or ""
            etichetta = f"Episodio {numero}" + (f" {resto}" if resto else "")
        return serie, stagione, numero, etichetta[:120]
    return None


_ALIAS_SERIE = {
    "ken il guerriero hokuto no ken": "Ken Il Guerriero",
    "ken ilguerriero hokuto no ken": "Ken Il Guerriero",
}


_CANONICO_CACHE: dict[tuple, tuple | None] = {}


def nome_serie_canonico(serie: str, stagione: int):
    """Nome serie ripulito per raggruppare varianti della stessa serie.

    Ritorna (nome, stagione) o None se il "nome" è generico
    ("Stagione 1", "EPISODIO", "Puntata": manca il titolo vero).
    In cache per (serie, stagione): gli episodi condividono il nome.
    """
    chiave_cache = (serie, stagione)
    if chiave_cache in _CANONICO_CACHE:
        return _CANONICO_CACHE[chiave_cache]
    risultato = _nome_serie_canonico(serie, stagione)
    if len(_CANONICO_CACHE) < 20000:
        _CANONICO_CACHE[chiave_cache] = risultato
    return risultato


def _nome_serie_canonico(serie: str, stagione: int):
    nome = serie.strip(" \t-–—|")
    nome = re.sub(r"^[^\wÀ-ÿ]+", "", nome).strip()
    nome = re.sub(r"(?i)^titolo:\s*", "", nome).strip()
    nome = re.sub(r"(?i)^\[?ep\.?\s*(sub\s*)?ita\]?\s*", "", nome).strip()
    nome = re.sub(r"[^\wÀ-ÿ\)]+$", "", nome).strip()
    nome = re.sub(r"[^\wÀ-ÿ\s\(\)'’.-]", "", nome).strip()
    if re.fullmatch(r"(?i)(stagione|serie|episodio|puntata|season)\s*\d*", nome):
        return None
    # Nome che inizia generico ("STAGIONE 2 SUB ITA",
    # "Stagione 3 ep.2- titolo", "Episodio 27.Titolo"): manca la
    # serie vera, niente cartella generica.
    if re.match(r"(?i)^(stagione|serie|episodio|puntata|season)\s*\d", nome):
        return None
    if not any(c.isalpha() for c in nome) and not stagione:
        # "¹07 108": nome solo numerico senza stagione, manca la serie.
        # Ma "24 1x01" / "3% 1x01" sono serie vere col nome numerico.
        return None
    # "PJ Masks (2016) Stagione 1" / "Heidi - Stagione 01 Episodi 39":
    # la stagione va nel campo stagione, non nel nome (niente doppioni).
    match = re.search(r"(?i)[\s\-–—]+stagione\s*(\d{1,2})\b.*$", nome)
    if match and len(nome[:match.start()].strip()) >= 3:
        if not stagione:
            stagione = int(match.group(1))
        nome = nome[:match.start()].strip(" -–—")
    nome = re.sub(r"(?i)\s+(episodio|puntata)$", "", nome).strip()
    if re.fullmatch(r"(?i)(stagione|serie|episodio|puntata|season)\s*\d*", nome):
        return None
    nome = _ALIAS_SERIE.get(normalizza(nome), nome)
    return nome, stagione


def titolo_generico(testo: str) -> bool:
    """True se il testo è solo un'intestazione generica, senza serie.

    "⭐STAGIONE 5⭐", "STAGIONE 2 SUB ITA", "Serie 3": non deve
    diventare il titolo corrente né la base di un episodio.
    """
    pulito = re.sub(r"[^\wÀ-ÿ ]", " ", testo or "")
    pulito = re.sub(r"\s+", " ", pulito).strip()
    return bool(re.fullmatch(
        r"(?i)(stagione|serie|episodio|puntata|season)\s*\d*"
        r"(\s+(sub\s*ita|ita))?", pulito)
        or re.fullmatch(r"[0-9⁰¹²³⁴⁵⁶⁷⁸⁹ ]+", testo or ""))


# -- riclassificazione Archivio storico ----------------------------------
# I vecchi record senza topic (categoria "Senza cartella", mostrati
# prima come "Archivio storico") vengono assegnati al volo a Film /
# Serie tv / Cartoni / Anime ita / Anime sub ita / Reality
# documentari. Lo stato non si tocca: la regola è reversibile e i
# video con un topic vero non vengono mai riclassificati (i nuovi
# arrivano già nel topic giusto). Anime e cartoni non sono
# distinguibili da nessun campo del record (il genere in scheda è
# quasi assente), quindi si usa una lista di nomi noti: prefissi del
# nome serie (per gli episodi) o del titolo (per i film di
# anime/cartoni). Le serie non in lista finiscono in Serie tv e si
# correggono a blocchi aggiungendo il nome qui sotto.

_ANIME_NOTI = frozenset({
    "7seeds", "a i c o", "a silent voice", "a whisker away", "adachi and shimamura",
    "adachi to shimamura", "agent aika", "akashic record",
    "akashic record of bastard magic instructor", "akira", "alderamin", "amaenaide yo",
    "ame iro cocoa", "ana hana", "ancient magus bride", "angel sanctuary", "angels egg",
    "ano hana", "anpanman", "ao haru ride", "appleseed", "aquarion", "arale", "arrietty",
    "ascendance of a bookworm", "astra lost in space", "astroganga", "attacco dei giganti",
    "attack on titan", "attack on titan junior high", "b tx", "bakeretsu hunter", "baki",
    "baki dou", "baki hanma", "bakugan", "bakuretsu hunter", "bakuten", "balatak", "baldios",
    "bambino pinocchio", "banana fish", "belladonna", "bem il mostro umano", "berserk",
    "black clover", "bleach", "bloom into you", "blu dragon", "blue dragon", "blue giant",
    "blue lock", "bocchi the rock", "boogiepop phantom", "boogiepop wa warawanai", "boruto",
    "bukeretsu hunter", "busamen gachi fighter", "bye bye earth", "cagaster",
    "calendar men", "candy candy", "capitan futuro", "capitan harlock", "capitan tsubasa",
    "captain tsubasa", "carole e tuesday", "carole etuesday", "caroletuesday", "cat s eye",
    "cavalieri dello zodiaco", "chainsaw man", "city hunter", "cityhunter", "claymore",
    "code geass", "combattler", "cowboy bebop", "crayon shin", "creamy mami",
    "cuore 1981", "cutey honey", "cutie honey", "cutie honey universe", "daikengo", "daimos",
    "daitarn", "daltanius", "daltanois", "dandadan", "darling in the franxx", "date a live",
    "death note", "death parade", "dekin no mogura", "delicious in dungeon", "demon slayer",
    "detective conan", "devichil", "devilman", "digimon", "dolce kati", "doraemon",
    "doredo doremi", "dotakon", "dr slump", "dr stone", "dragon ball", "dragon pilot",
    "dress up darling", "dunbine", "dungeon meshi", "elfen lied", "ergo proxy", "eureka seven",
    "evangelion", "eve no jikan", "evviva zorro", "excel saga", "fairy tail", "fantaman",
    "farming life in another world", "fatal fury", "fate stay night", "flcl", "frieren",
    "fruits basket", "full metal alchemist", "full metal panic", "fullmetal panic",
    "fumetsu no anata he", "furi kuri", "gakeen", "gankutsuou", "gatchaman", "mirmo", "gaken", "dai guard", "transformers robot in disguise", "speed racer",  "soul eater", "souleater", "georgie",
    "ghost in the shell", "giant robot", "given", "gigi la trottola", "ginguiser", "gleipnir",
    "god mars", "god mazinger", "god sigma", "goldrake", "goldrake u", "golion", "gordian",
    "gormiti", "gotriniton", "grand blue", "grande mazinga", "great teacher onizuka", "grendizer",
    "groizer x", "gto", "gun gale online", "gundam", "guyver", "haibane renmei", "harlock",
    "heidi", "hello sandybell", "hello spank", "hellsing", "hi score girl",
    "high school of the dead", "high score girl", "high score girl extra", "highscoregirl",
    "highscoregirlextra", "hina matsuri", "hisonetomasotan", "hokuto no ken", "holly e benji",
    "horimiya", "host club", "huckleberry finn", "hungry heart", "hunter x hunter",
    "i figli del lupo", "i m a noble on the brink of ruin", "i racconti di terramare", "ideon",
    "il castello errante di howl", "il grande mazinga", "il libro della giungla anime",
    "il mio amico patrasche", "il mio amico patrasche nello e patrasche", "il mio vicino totoro",
    "il piccolo guerriero", "il villaggio incantato di pinocchio", "in questo angolo di mondo",
    "inazuma eleven", "incantevole creamy", "inspectre", "inspectre mini anime", "inuyasha",
    "invincibile dendoh", "invincibile shogun", "isekai", "jane e micci", "jeeg",
    "josee the tiger and the fish", "jujutsu kaisen", "jungle book shonen mowgli", "k project",
    "k return of kings", "kaguya sama", "kaiju no 8", "kakegurui", "kaleido star",
    "kanata no astra", "karakuri circus", "kemono jihen", "ken il guerriero",
    "kiki consegne a domicilio", "kimba", "kimba il leone bianco", "kimetsu", "kimi ni todoke",
    "kimi no na wa", "kinnikuman", "kirby", "kiseiju", "kizetsu yuusha", "koe no katachi",
    "konosuba", "koujo denka no kateikyoushi", "kyoukai senki", "l imbattibile daitarn",
    "l invincibile dendoh", "l invincibile shogun", "l uomo tigre", "la citta incantata",
    "la collina dei papaveri", "la leggenda di zorro", "la ragazza che saltava nel tempo",
    "la storia della principessa splendente", "la tartaruga rossa", "lady lady", "lamu",
    "le avventure della dolce kati", "le avventure di huckleberry finn",
    "le nuove avventure di huckleberry finn", "le nuove avventure di kimba",
    "le nuove avventure di pinocchio", "let s and go", "look back", "love hina",
    "lu over the wall", "lupin iii", "lupin the third", "lycoris recoil", "ma che magie doremi",
    "macross", "made in abyss", "magica doremi", "magica emi", "magico dan",
    "maps la leggenda dell uragano", "mary e il fiore della strega", "mashle", "mazinga",
    "mazinger", "mazinkaiser", "megaton kyuu musashi", "microsuperman", "mila e shiro",
    "mille magie doremi", "millennium actress", "mimi e la nazionale",
    "mimi e le ragazze della pallavolo", "mirai", "misfit of demon king academy", "mix master",
    "mob psycho", "monster hunter stories", "monster rancher", "monsuno",
    "mushoku tensei", "my little monster", "my unique skill makes me op",
    "my unique skill makes me op even at level", "nana", "naruto", "necronomico",
    "nel 2018 ha avuto inizio la produzione di un nuovo adattamento animato barbapapa",
    "neon genesis evangelion", "netflix ona", "netsuzou trap", "night has come", "ninja boy",
    "nino il mio amico ninja", "no game no life", "occhi di gatto", "ojamajo",
    "ojisan and marshmallow", "one piece", "orbital children", "osamake", "oshi no ko",
    "oshinoko", "ouran high school host club", "ousama ranking", "overlord",
    "palla al centro per rudy", "paprika", "paradise kiss", "paranoia agent", "patlabor",
    "patrasche", "pepero", "perfect blue", "piccoli problemi di cuore", "pippi calze lunghe",
    "pippi calzelunghe", "pluto", "pokemon", "ponyo", "principessa mononoke",
    "principesse gemelle", "prison school", "problem children are coming from another world",
    "promised neverland", "puniru wa kawaii slime", "quando c era marnie", "ranking of kings",
    "ranma", "rave", "re zero", "record of ragnarok", "revisions", "rezero", "ride your wave",
    "robotech", "robottino", "rossana", "sailor moon", "saint s magic power", "saint seiya",
    "salamander", "samurai pizza cats", "sandy dai mille colori", "sazae san", "scan2go",
    "school rumble", "scissor seven", "seraph of the end", "serial experiments lain", "servamp",
    "seven deadly sins", "seven deadly sins four knights of the apocalypse", "shaman king",
    "shamanking", "shangri la frontier", "shield hero", "shigatsu wa kimi no uso", "shin chan",
    "shin cutey honey", "shin hakkenden", "shin no nakama ja nai to yuusha no party", "shingeki",
    "si alza il vento", "slam dunk", "slamdunk", "solo leveling", "sono bisque doll",
    "sorriso d argento", "soul taker", "sousou no frieren", "spirited away", "spy x family",
    "starblazers", "subarashiki kono sekai", "summer wars", "super kid", "super robot 28",
    "superbook", "suzume", "sword art online", "tate no yuusha", "tenjou tenge",
    "tenshi no tamago", "terror in resonance", "texhnolyze", "the 8th son",
    "the ancient magus bride", "the first slam dunk", "the knight in the area",
    "the misfit of demon king academy", "the orbital children", "the promised neverland",
    "the saint s magic power", "the seven deadly sins",
    "the seven deadly sins four knights of the apocalypse", "the soul taker", "tiger and bunny",
    "tiger bunny", "tiger e bunny", "tiger mask", "time bokan", "time of eve", "to your eternity",
    "tokio magnitude", "tokyo ghoul", "tokyo godfathers", "tokyo magnitude", "toradora", "toriko",
    "totoro", "transformers cybertron", "transformers energon", "transformers headmasters",
    "transformers masterforce", "transformers robots in disguise 2001", "trider g7", "trigun",
    "tsuihousha shokudou", "ufo diapolon", "ultimate muscle", "ultimatemuscle", "uomo tigre",
    "urusei yatsura", "ushio e tora", "ushio to tora", "utena", "vampire knight",
    "villaggio incantato di pinocchio", "vinland saga", "violet evergarden", "violetevergarden",
    "voltes v", "voltron", "vultus", "weathering with you", "welcome to demon school",
    "wind breaker", "wolf children", "wolf girl black prince", "wonder egg priority", "x 1999",
    "x bomber", "xabungle", "yagate kimi ni naru", "yakusokunoneverland", "yattaman", "yawara",
    "yofukashi no uta", "yona la principessa scarlatta", "your lie in april", "your name",
    "yu degli spettri", "yu gi oh", "yu yu hakusho", "yuusha party wo tsuihou sareta", "zambot 3",
    "zutaboro reijou",
})

_CARTONI_NOTI = frozenset({
    "2 cani stupidi", "3below", "44 gatti", "a bug s life", "abominable and the invisible city",
    "ace ventura", "ace ventura pet detective", "action man", "adventure time",
    "adventures of sonic the hedgehog", "aladdin", "alice nel paese delle meraviglie",
    "alice s wonderland bakery", "alien tv", "alieni pazzeschi", "all anima",
    "alla ricerca di dory", "alla ricerca di nemo", "american dad", "amphibia", "angry birds",
    "animaniacs", "antz", "atlantis l impero perduto", "atom ant",
    "avatar la leggenda di aang", "avatar la leggenda di korra", "avatarlaleggendadiaang",
    "avatarlaleggendadikorra", "avengers assemble", "avengers united they stand",
    "back to the future animated series", "bambino pinocchio", "barbapapa", "barney",
    "basil l investigatopo", "batman beyond", "batman cavaliere della notte",
    "batman of the future", "batman tas", "batman the animated series",
    "batman the brave and the bold", "battletoads", "baymax", "bear nella grande casa blu",
    "bebefinn", "beetlejuice", "ben and holly", "ben e holly", "betty boop", "beware the batman",
    "bianca e bernie", "bianca e bernie nella terra dei canguri", "biancaneve", "big hero 6",
    "big hero 6 the series", "big mouth", "bill and ted s excellent adventures", "bing",
    "bing bunny", "bingo e rolly", "blaze", "blaze and the monster machines",
    "blaze e le mega macchine", "bluey", "bluto", "bob aggiustatutto", "bob s burgers",
    "bob the builder", "bojack horseman", "bolt un eroe a quattro zampe", "boss baby",
    "braccio di ferro", "braccobaldo", "bravestarr", "bugs bunny", "bun bun", "caillou",
    "calimero", "calimero 3d", "capitan cavey", "captain caveman", "captain n",
    "captain n the game master", "care bears", "carmen sandiego", "cars on the road",
    "casper", "casper il fantasmino", "cattivissimo me", "cenerentola",
    "challenge of the superfriends", "che papa braccio di ferro", "chicken little",
    "chip n dale park life", "chuggington", "cip e ciop vita da park", "classic spider man",
    "clifford", "cocomelon", "corto maltese", "curioso come george",
    "curious george", "daniel tiger", "danny phantom", "darkstalkers", "darkwing duck",
    "david gnomo", "dc super hero girls", "dennis la minaccia", "dennis the menace",
    "despicable me", "detective pikachu", "disenchantment", "doc mcstuffins",
    "donkey kong country", "dora l esploratrice", "dora the explorer", "dottoressa peluche",
    "double dragon", "dragon trainer", "dragons", "dragons squadra di salvataggio",
    "dream productions", "droopy", "ducktales", "ducktales 2017", "ducktales avventure di paperi",
    "dug days", "dumb and dumber", "dynomutt", "earthworm jim", "ed edd eddy", "elena di avalor",
    "elena of avalor", "elmo", "emergency plus 4", "encanto", "eureka", "family guy",
    "fancy nancy", "fantastic four", "fantastic four animated series",
    "fast and furious spy racers", "fast e furious spy racers", "fat albert", "felix il gatto",
    "felix the cat", "filmation s ghostbusters", "final space", "finding dory", "finding nemo",
    "firebuds", "fireman sam", "flintstones", "flipper e lopaka", "fragolina dolcecuore",
    "freakazoid", "frozen 2", "frozen ii", "frozen ii il segreto di arendelle",
    "frozen il regno di ghiaccio", "futurama", "gabby s dollhouse", "gadget e gadgettini",
    "galactik football", "gargoyles", "gatte per magia", "generator rex", "ghostbusters",
    "gli antenati", "gli aristogatti", "gli gnomi delle montagne", "gli incredibili",
    "gli octonauti", "gli orsetti del cuore", "gli snorky", "glitch techs",
    "grandi uomini per grandi idee", "gravity falls", "green lantern", "griffin", "grisu", "grisù",
    "groot", "groovie goolies", "guardiani della galassia", "guardians of the galaxy",
    "guardians of the galaxy animated series", "gumball", "hailey s on it", "hamster e gretel",
    "harley quinn", "he man", "he-man", "heidi 3d", "hercules", "hey duggee", "hilda", "hot stuff",
    "how to train your dragon", "huckleberry hound", "hulk and the agents of smash",
    "hulk e gli agenti smash", "hulk e gli agenti", "human resources", "huntik", "hurricanes", "i am groot", "i croods",
    "i fantastici 4", "i fiocchi di minnie", "i flintstones", "i griffin", "i muppet babies",
    "i pinguini di madagascar", "i pronipoti", "i puffi", "la strada per el dorado", "el dorado", "i robinson una famiglia spaziale",
    "i simpson", "i superamici", "idefix", "il diario di darwin", "il gobbo di notre dame",
    "il grinch", "il libro della giungla", "il meraviglioso mondo di topolino",
    "il mio amico huck", "il piccolo regno di ben e holly", "il principe dei draghi",
    "il re leone", "il trenino thomas", "il villaggio incantato",
    "il vostro amichevole spider man di quartiere", "in the night garden", "inside job",
    "inside out", "inside out 2", "inspector gadget", "insuperabili x men", "inumanoids",
    "invincible", "ippotommaso", "iron man animated series", "ispettore gadget",
    "jake e i pirati dell isola che non c e", "jem and the holograms",
    "josie and the pussycats", "jumanji", "jurassic world camp cretaceous",
    "jurassic world nuove avventure", "justice league", "justice league unlimited", "kiff",
    "king of the hill", "kipo", "kipo and the age of wonderbeasts",
    "kipo e l era delle creature meravigliose", "kirby right back at ya", "koda fratello orso",
    "krypto the superdog", "kung fu panda", "kung fu panda legends of awesomeness",
    "kung fu panda mitiche avventure", "kung fu panda the paws of destiny", "l incredibile hulk",
    "l ispettore gadget", "l orso yoghi", "l uomo ragno e i suoi fantastici amici",
    "la banda dei cinque", "la bella addormentata", "la bella addormentata nel bosco",
    "la bella e la bestia", "la carica dei 101", "la carica dei cento e uno", "la casa di gabby",
    "la casa di topolino", "la casa divertente di topolino", "la famiglia addams",
    "la famiglia mezil", "la guardia del re leone", "la nuova famiglia addams", "la pantera rosa",
    "la piccola lulu", "la principessa e il ranocchio", "la sirenetta", "la spada nella roccia",
    "laff a lympics", "lanterna verde", "lassie rescue rangers", "le avventure di bianca e bernie",
    "le avventure di peter pan", "le avventure di pinocchio", "le avventure di tin tin",
    "le avventure di winnie the pooh", "le follie dell imperatore",
    "le nuove avventure di pinocchio", "le tartarughe ninja", "legion of super heroes",
    "lego frozen", "lego legends of chima", "leo e tig", "leo the wildlife ranger",
    "leroy e stitch", "lilo e stitch", "lilo stitch", "lion guard", "lion king", "lippy e hardy",
    "lo straordinario mondo di gumball", "looney tunes", "lorax", "lower decks", "lucky luke",
    "madagascar", "madagascar a little wild", "magilla", "magilla gorilla", "maledetti scarafaggi",
    "marblegen", "martin mystere", "marvel s m o d o k", "marvel s moon girl and devil dinosaur",
    "marvel s spider man", "marvel s spidey and his amazing friends", "marvel what if",
    "masha and the bear", "masha e orso", "masters of the universe", "maya e i tre guerrieri",
    "mega man", "mia and me", "mia me", "mickey mouse clubhouse", "mickey mouse funhouse",
    "mickey mouse mixed up adventures", "mighty express", "mignolo e prof", "minions",
    "minnie s bow toons", "mira detective reale", "mira royal detective", "miraculous", "moana",
    "moana 2", "modok", "molly mcgee", "monsters e co", "monsters inc", "monsters university",
    "moon girl and devil dinosaur", "mortal kombat defenders of the realm", "mucche alla riscossa",
    "mulan", "muppet babies", "mushmouse", "mutant league", "my favorite martians",
    "my little pony", "oceania", "oceania 2", "octonauti", "octonauts", "oggy", "olive oyl",
    "oliver e company", "orso yoghi", "pantera rosa", "papyrus", "patrick stella", "paw patrol",
    "paw patrol il film", "peppa", "peppa pig", "pet alien", "peter pan", "pets",
    "pets vita da animali", "pink panther", "pinky and the brain", "pinocchio",
    "pinocchio and friends", "pinocchio and friends serie", "pisellino", "pj masks", "pocahontas",
    "poldo", "pollicina", "pop pixie", "popeye", "postino pat", "postman pat", "pound puppies",
    "prodigy", "puffi", "punkin puss", "puppy dog pals", "pupstruction",
    "questo mondo non mi rendera cattivo", "rainbow brite", "ralph spacca internet",
    "ralph spaccatutto", "rapunzel", "rapunzel l intreccio della torre", "ratatouille",
    "raya e l ultimo drago", "red e toby", "regular show", "richie rich", "rick and morty",
    "ricochet rabbit", "rise of the teenage mutant ninja turtles", "ritorno al futuro",
    "ritorno al futuro serie animata", "road runner", "robin hood", "robocar poli", "rusty rivets",
    "sabrina", "sam il pompiere", "samurai jack", "saturdays", "scooby doo", "scooby doo show",
    "scooby-doo", "secret squirrel", "sesame street", "she ra",
    "she ra and the princesses of power", "she ra e le principesse guerriere",
    "she ra princess of power", "shimmer and shine", "shimmer e shine", "shrek",
    "siamo fatti cosi", "silver surfer", "silver surfer animated series", "silverhawks", "simpson",
    "slugterra", "smurfs", "snorks", "snorky", "sofia la principessa", "sofia the first",
    "solar opposites", "sonic boom", "sonic il film", "sonic the hedgehog",
    "sonic underground", "sonic x", "south park", "spider man", "spider man l uomo ragno",
    "spider man the animated series", "spider man unlimited", "spider woman", "spiderman",
    "spiderman unlimited", "spidey e i suoi fantastici amici", "spirit avventure in liberta",
    "spirit cavalcando liberi", "spirit riding free", "spongebob", "spoopy", "squiddly diddly",
    "star contro le forze del male", "star trek lower decks", "star trek prodigy",
    "star vs le forze del male", "star vs the forces of evil", "static shock", "steven universe",
    "strange world", "strange world un mondo strano", "strappare lungo i bordi",
    "strawberry shortcake", "street fighter", "super friends",
    "super friends the legendary super powers show", "super gulp", "super hero squad",
    "super mario bros il film", "super mario bros movie", "super mario world", "super pigiamini",
    "super wings", "superbook", "supa strikas", "supergulp", "superkitties", "superman animated series",
    "tales of arcadia", "tales of the teenage mutant ninja turtles", "talking tom", "talpilandia",
    "taron e la pentola magica", "tartarughe ninja", "tarzan", "tayo", "teen titans",
    "teen titans go", "teenage mutant ninja turtles", "teletubbies", "tex avery",
    "the addams family", "the addams family 1992", "the adventures of super mario bros 3",
    "the adventures of superboy", "the all new popeye hour", "the archies",
    "the avengers earth s mightiest heroes", "the batman", "the beetlejuice animated series",
    "the boss baby back in business", "the brady kids", "the chicken squad", "the cleveland show",
    "the croods family tree", "the dragon prince", "the flintstones", "the ghost and molly mcgee",
    "the great grape ape show", "the grinch", "the incredible hulk animated series",
    "the incredibles", "the jetsons", "the last kids on earth", "the legend of zelda",
    "the lion guard", "the lion king", "the magic school bus", "the mask",
    "the mask animated series", "the midnight gospel", "the new adventures of gilligan",
    "the new adventures of he man", "the new adventures of superman", "the new batman adventures",
    "the oddball couple", "the owl house", "the paw paw bears", "the penguins of madagascar",
    "the pink panther", "the real ghostbusters", "the rocketeer",
    "the secret lives of waldo kitty", "the simpsons", "the smurfs", "the spectacular spider man",
    "the super mario bros movie", "the super mario bros super show",
    "the super powers team galactic guardians", "the tick", "the tom and jerry show",
    "the wonderful world of mickey mouse", "the world s greatest super friends",
    "the zeta project", "thomas and friends", "thomas e i suoi amici", "thundercats",
    "tickety toc", "tigersharks", "tin tin", "tintin", "tmnt", "tom and jerry",
    "tom and jerry show", "tom e jerry", "top cat", "top wing", "topolino e gli amici in gara",
    "tots", "touché turtle", "toy story", "transformers g1", "transformers robots in disguise",
    "trash truck", "trollhunters", "trollhunters i racconti di arcadia", "trolls",
    "trolls the beat goes on", "trolls trollstopia", "true e il regno arcobaleno", "tulipop",
    "ultimate spider man", "un mondo strano", "una vita da dug", "uncle grandpa", "vaiana",
    "vampirina", "visionaries", "vita da animali", "vixen", "voltron",
    "voltron legendary defender", "wall e", "wally gator", "watch the cleveland show", "waybuloo",
    "wendy", "what if", "where on earth is carmen sandiego", "wile e coyote", "willy coyote",
    "willy coyoye", "wimpy", "wing commander academy", "winnie the pooh",
    "winnie the pooh nuove avventure nel bosco dei 100 acri", "winsome witch", "winx", "winx club",
    "wizards", "wolf king", "wolverine and the x men", "wolverine e gli x men",
    "wreck it ralph", "x men evolution", "x men the animated series", "yoghi", "yogi bear",
    "young justice", "your friendly neighborhood spider man", "z la formica", "zak storm",
    "zerocalcare", "zootopia", "zootropolis", "zootropolis plus",
})

_REALITY_NOTI = frozenset({
    "alta infedelta", "intervista a verissimo", "verissimo",
    "cucine da incubo", "le voci della savana", "la voce della savana",
    "riscopriamo le americhe", "viaggio ai confini dell universo",
    "ti spedisco in convento", "soy georgina", "grande fratello",
    "l isola dei famosi", "isola dei famosi", "temptation island",
    "uomini e donne", "masterchef", "bake off", "x factor",
    "italia s got talent", "italias got talent", "ballando con le stelle",
    "pechino express", "amici di maria de filippi", "tu si que vales",
    "c e posta per te", "le iene", "striscia la notizia",
    "quarto grado", "fuori dal coro", "diritto e rovescio",
    "zona bianca", "ore 14", "chi l ha visto", "storie italiane",
    "la vita in diretta", "pomeriggio cinque", "mattino cinque",
    "domenica in", "che tempo che fa", "presadiretta",
    "ulisse il piacere della scoperta", "freedom oltre il confine",
    "superquark", "lineablu", "kilimangiaro",
    "alle falde del kilimangiaro", "borghi d italia", "melaverde",
    "ricette all italiana", "fatto in casa per voi", "cotto e mangiato",
    "la prova del cuoco", "detto fatto", "i fatti vostri", "mezzogiorno in famiglia",
    "domenica live", "live non e la d urso", "pomeriggio 5", "mattino 5",
    "lo sportello di forum", "agora", "tagada", "di martedi",
    "piazzapulita", "otto e mezzo", "in onda", "l aria che tira",
    "coffee break", "omnibus", "newsroom", "sky tg24", "tg1", "tg2", "tg3",
    "tg4", "tg5", "studio aperto", "tg la7", "documentario",
    "docuserie", "national geographic", "discovery channel", "bbc earth",
    "pianeta terra", "planet earth", "our planet", "cosmos",
    "detectives casi risolti e irrisolti", "kinder e ferrero",
    "prop culture", "atto d infedelta",
})

# Serie lunghe/telenovele: episodi col solo numero finale ("Flor 42")
# sono puntate, non sequel di film.
_SERIE_LUNGHE = frozenset({
    "cuore selvaggio", "la signora in rosa", "flor", "flor 1", "flor 2",
    "soy luna", "chica vampiro", "grachi", "azucena", "huracan",
    "amore proibito", "la forza dell amore", "gemelli nel segno del destino",
    "cuore di pietra", "marina", "rebelde", "la regina del sud",
    "terra de lobos", "il tempo del coraggio e dell amore",
    "cilek kokusu", "love is in the air", "daydreamer", "mr wrong",
    "le ali del cuore", "endless love", "kara sevda", "terramara",
    "la promessa", "il paradiso delle signore", "un posto al sole",
    "cento vetrine", "vivere", "incantesimo", "la squadra", "carabinieri",
    "distretto di polizia", "ris delitti imperfetti", "r i s delitti imperfetti",
    "r i s roma delitti imperfetti", "squadra antimafia",
    "l onore e il rispetto", "il capo dei capi", "romanzo criminale",
    "suburra", "gomorra", "1992", "1993", "1994", "the young pope",
    "the new pope", "l amica geniale", "my brilliant friend",
})

# Serie live action note: vincono su anime/cartoni e sul SUB ITA
# (una serie dal vivo sottotitolata resta in Serie tv, non va in
# Anime sub ita; Robin Hood e Famiglia Addams qui sono le serie
# dal vivo, non i cartoni).
_SERIE_LIVE_NOTI = frozenset({
    "vita da strega", "happy days", "le sorelle mcleod", "soy luna",
    "the middle", "otto sotto un tetto", "magnum p i", "magnum pi",
    "la forza dell amore", "flor", "the flash", "desperate housewives",
    "dr house", "carabinieri", "arrow", "genitori in blue jeans",
    "una mamma per amica", "la signora in rosa", "once upon a time",
    "the good wife", "la tata", "hazzard", "one tree hill",
    "daydreamer", "xena", "ai confini della realta", "ribelle",
    "mike molly", "grimm", "henry danger", "lost", "gossip girl",
    "chica vampiro", "martina e il campanello misterioso", "nikita",
    "private practice", "ally mcbeal", "the closer",
    "legends of tomorrow", "supergirl", "alias", "in treatment",
    "bull", "american housewife", "person of interest", "the mentalist",
    "the 100", "jane the virgin", "baby daddy", "blindspot", "raven",
    "gotham", "a team", "highlander", "dexter", "sun college",
    "remington steele", "grace and frankie", "scorpion", "robin hood",
    "la famiglia addams", "la nuova famiglia addams", "fisica o chimica",
    "charmed", "wonder woman", "hemlock grove", "scream", "cilek kokusu",
    "strike", "chapelwaite", "a good girl s guide to murder",
    "the l word", "acab", "echo", "cuore selvaggio", "grachi",
    "azucena", "huracan", "amore proibito", "gemelli nel segno del destino",
    "love is in the air", "mr wrong", "k c agente segreto",
    "game shakers", "victorious", "hannah montana", "nicky ricky dicky e dawn",
    "true blood", "battlestar galactica", "tutti pazzi per amore",
    "bosch", "station 19", "lois e clark", "hart of dixie", "reign",
    "il trono di spade", "siren", "veronica mars", "dawson creek",
    "z nation", "van helsing", "the magicians", "squadra antimafia",
    "r i s", "better call saul", "manifest", "skam italia",
    "sleepy hollow", "roswell", "the crown", "being human",
    "the affair", "i ragazzi del muretto", "kebab for breakfast",
    "the bold type", "you me her", "the good fight", "bates motel",
    "boris", "orphan black", "fargo", "good girls", "hunter street",
    "cobra kai", "la casa di carta", "lie to me", "downton abbey",
    "big sky", "the last kingdom", "animal kingdom", "the strain",
    "the following", "la spada della verita", "kyle xy", "preacher",
    "poldark", "ozark", "god friended me", "revolution", "torchwood",
    "the big c", "make it break", "monica chef", "deadly tropics",
    "hannibal", "salem", "misfits", "colony", "being human uk",
    "shetland", "undateable", "the umbrella academy", "black sails",
    "le voci della savana", "sex education", "black mirror",
    "peaky blinders", "harrow", "the great", "avvocato di difesa",
    "ginny georgia", "versailles", "the gifted", "scream queens",
    "runaways", "l onore e il rispetto", "il cacciatore",
    "il restauratore", "falcon beach", "scissione", "severance",
    "v visitors", "legion", "atlantis", "dante balestra",
    "jessica jones", "daredevil", "luke cage", "iron fist",
    "the defenders", "the punisher", "agents of shield",
    "agent carter", "inhumans", "cloak dagger", "runaways",
    "the gifted", "legion", "gifted", "the boys", "invincible live",
    "gen v", "fallout", "the last of us", "house of the dragon",
    "the rings of power", "gli anelli del potere", "wednesday",
    "mercoledi", "stranger things", "the witcher", "money heist",
    "squid game", "alice in borderland", "dark", "1899", "the oa",
    "sense8", "the umbrella academy", "locke and key", "locke key",
    "shadow and bone", "tenebre e ossa", "the sandman", "kaos",
    "the gentleman", "ripley", "fallout", "shogun", "the penguin",
    "agatha all along", "wandavision", "loki", "hawkeye", "moon knight",
    "ms marvel", "she hulk", "secret invasion", "echo", "ironheart",
    "daredevil born again", "the falcon and the winter soldier",
    "falcon and the winter soldier", "the winter soldier",
})

# Nomi ambigui per i film singoli: la serie è un cartone/anime, ma il
# film con lo stesso nome può essere live action (Batman, Iron Man).
# Per gli episodi vale la lista; per i film singoli vanno in Film,
# salvo marcatori espliciti di animazione nel titolo.
_AMBIGUI_FILM = frozenset({
    "batman", "superman", "spiderman", "spider man", "iron man",
    "hulk", "l incredibile hulk", "thor", "hercules", "aladdin",
    "mulan", "tarzan", "pocahontas", "cenerentola", "biancaneve",
    "la bella e la bestia", "la sirenetta", "pinocchio", "peter pan",
    "robin hood", "alice nel paese delle meraviglie", "dumbo",
    "bambi", "il libro della giungla", "la carica dei 101",
    "gli aristogatti", "le avventure di winnie the pooh",
    "winnie the pooh", "i fantastici 4", "fantastic four",
    "x men", "wolverine", "deadpool", "daredevil", "elektra",
    "ghost rider", "blade", "spawn", "hellboy", "constantine",
    "watchmen", "v per vendetta", "sin city", "300", "the mask",
    "garfield", "scooby doo", "tom e jerry", "tom and jerry",
    "looney tunes", "bugs bunny", "casper", "richie rich",
    "sabrina", "josie and the pussycats", "fat albert",
    "la famiglia addams", "the addams family", "beetlejuice",
    "ghostbusters", "inspector gadget", "ispettore gadget",
    "dennis la minaccia", "dennis the menace", "the smurfs",
    "i puffi", "la strada per el dorado", "el dorado", "alvin superstar", "alvin and the chipmunks",
    "yogi bear", "orso yoghi", "top cat", "huckleberry hound",
    "braccobaldo", "magilla gorilla", "wally gator", "droopy",
    "felix il gatto", "felix the cat", "betty boop", "popeye",
    "braccio di ferro", "olive oyl", "bluto", "wimpy",
})

_TITOLI_GENERICI_STORICO = re.compile(
    r"^(?:ep|episodio|puntata)(?: sub(?: ita)?| ita)?$"
    r"|^sigla(?: iniziale| finale| giapponese| completa| ita| japan)?$"
    r"|^(?:ova|oav)(?: \d+)?$"
    r"|^(?:film|trama|special|speciale|prima parte|seconda parte"
    r"|parte \d+|capitolo \d+|volume \d+|finale|trailer|promo)$")

_PATTERN_EPISODIO_ESPLICITO = re.compile(
    r"(?i)(?:\b\d{1,2}\s*[x×]\s*\d{1,3}\b|\bs\d{1,2}\s*e\d{1,3}\b"
    r"|\b(?:episodio|ep\.?|puntata|lesson|lezione)[\s\-–—]*\d{1,3}\b"
    r"|-ep-\s*\d|#ep\.?\s*\d)")


_MATCH_CACHE: dict[tuple, str | None] = {}


def _match_nome(nome_norm: str, insieme: frozenset):
    """Chiave nota più lunga presente nel nome normalizzato, o None.

    Controlla tutti gli n-grammi di parole (max 8): così "il grande
    mazinga" e "watch the cleveland show" trovano la loro chiave
    anche se non è all'inizio. In cache per nome: gli episodi di una
    serie condividono il nome, così /cartelle resta veloce.
    """
    chiave_cache = (nome_norm, id(insieme))
    if chiave_cache in _MATCH_CACHE:
        return _MATCH_CACHE[chiave_cache]
    parole = nome_norm.split()
    migliore = None
    for inizio in range(len(parole)):
        for fine in range(inizio + 1, min(len(parole), inizio + 8) + 1):
            chiave = " ".join(parole[inizio:fine])
            if chiave in insieme and (migliore is None
                                      or len(chiave) > len(migliore)):
                migliore = chiave
    if len(_MATCH_CACHE) < 20000:
        _MATCH_CACHE[chiave_cache] = migliore
    return migliore


def _cartella_animata(nome_norm: str):
    """(cartella, chiave) se il nome è di un anime/cartone noto."""
    chiave_anime = _match_nome(nome_norm, _ANIME_NOTI)
    chiave_cartoni = _match_nome(nome_norm, _CARTONI_NOTI)
    if chiave_anime and chiave_cartoni:
        # Vince la chiave più lunga (più specifica): "heidi 3d"
        # (cartone) batte "heidi" (anime).
        if len(chiave_cartoni) > len(chiave_anime):
            return CARTELLA_CARTONI, chiave_cartoni
        return CARTELLA_ANIME, chiave_anime
    if chiave_anime:
        return CARTELLA_ANIME, chiave_anime
    if chiave_cartoni:
        return CARTELLA_CARTONI, chiave_cartoni
    return None


def cartella_storico(riga) -> str:
    """Cartella per un vecchio record senza topic (Archivio storico).

    Regole approvate da Francesco il 28/12/2026: reality in Reality
    documentari, telenovele in Serie tv, film di anime/cartoni con
    la loro serie, sigle e OVA trattati come film, titoli generici
    senza nome in "Da sistemare", SUB ITA in Anime sub ita.
    """
    titolo = riga.get("prima_frase", "") or ""
    nome = normalizza(titolo)
    if nome.startswith("titolo "):
        nome = nome[len("titolo "):]
    if (not nome or _TITOLI_GENERICI_STORICO.match(nome)
            or (len(nome.split()) <= 4 and titolo_generico(titolo))):
        return CARTELLA_DA_SISTEMARE
    analisi = analizza_episodio(titolo)
    canonico = (nome_serie_canonico(analisi[0], analisi[1])
                if analisi else None)
    if analisi and not canonico:
        # Etichetta episodio senza nome serie ("¹07 108"): non
        # classificabile dal titolo.
        return CARTELLA_DA_SISTEMARE
    parole = set(nome.split())
    if parole & {"sigla", "ova", "oav", "opening", "ending"}:
        # Sigle e OVA: trattati come film (decisione del 16/12).
        return CARTELLA_FILM
    nome_serie = normalizza(canonico[0]) if canonico else nome
    if _match_nome(nome_serie, _REALITY_NOTI):
        return CARTELLA_REALITY
    sottotitolato = bool(
        re.search(r"\bsub\s*ita\b|\bsubita\b|\bsub it\b", nome))
    # Episodio vero o sequel di film? Il pattern esplicito (1x01,
    # Ep. 3, Serie-12, "1. Titolo") è una puntata; il solo numero
    # finale piccolo ("Scary Movie 2") è un sequel, salvo serie
    # lunghe/anime/cartoni/reality noti o numero alto.
    episodio = False
    if analisi and canonico:
        solo_finale = bool(
            re.search(r"\s\d{1,3}$", titolo.strip())
            and not _PATTERN_EPISODIO_ESPLICITO.search(titolo)
            and not re.search(r"(?i)\b(stagione|season)\b", titolo))
        if not solo_finale:
            episodio = True
        elif (analisi[2] >= 7
                or _cartella_animata(nome_serie)
                or _match_nome(nome_serie, _SERIE_LUNGHE)
                or _match_nome(nome_serie, _REALITY_NOTI)):
            episodio = True
    if _match_nome(nome_serie, _SERIE_LIVE_NOTI):
        # Serie dal vivo nota: resta in Serie tv anche se
        # sottotitolata o con lo stesso nome di un cartone.
        return CARTELLA_SERIE if episodio else CARTELLA_FILM
    animata = _cartella_animata(nome_serie if analisi else nome)
    if animata:
        cartella, chiave = animata
        if (not episodio and chiave in _AMBIGUI_FILM
                and not parole & {"animato", "animata", "animated",
                                  "cartoon", "anime"}):
            return CARTELLA_FILM
        if sottotitolato and cartella == CARTELLA_ANIME:
            return CARTELLA_ANIME_SUB
        return cartella
    if sottotitolato and episodio:
        # Episodio sottotitolato di serie ignota: quasi sempre anime.
        # I film dal vivo sottotitolati restano invece in Film.
        return CARTELLA_ANIME_SUB
    if episodio:
        return CARTELLA_SERIE
    if "animazione" in normalizza(riga.get("info", "")):
        return CARTELLA_CARTONI
    return CARTELLA_FILM



# Correzioni titolo dei 575 record storici dubbi (245 "Da sistemare"
# + 330 episodi con nome gruppo strano), risolti il 28/12/2026 col
# metodo indicato da Francesco: dal record si risale al messaggio
# originale nel gruppo "Film e Serie TV!" e si salgono i messaggi
# precedenti fino alla scheda col nome vero della serie/film.
# Chiave: file_unique_id (identità stabile del video). Il titolo
# corretto vive solo in memoria: salva() rimette l'originale nello
# stato.json, così la correzione è reversibile e lo stato non viene
# riscritto. Sigle e OVA restano trattati come film (16/12/2026).
_CORREZIONI_TITOLI_STORICO = {
    # 10 record "Senza descrizione" (prima_frase vuota), risolti il
    # 29/12/2026 dalla scheda vicina nel gruppo: caption aggiunta con
    # una modifica dopo il video, o scheda oltre la finestra di 10 min.
    'AgAD7wEAAtA_gEc': 'E noi come stronzi rimanemmo a guardare (2021)',  # '' id 23447
    'AgAD6RQAAuQKyVI': 'Dalla mia Finestra – Al di là del Mare (2023)',  # '' id 41309
    'AgADEA8AAvcquFM': 'THE SEED – IL SEME DEL MALE (2021)',  # '' id 87594
    'AgAD7AwAAuRnqVM': "L'incantesimo del lago (1994)",  # '' id 90555
    'AgADnR0AAigpIFI': 'Roofman (2025)',  # '' id 90564
    'AgADJA8AAnjSEVc': 'Roberto Succo (2001)',  # '' id 90622
    'AgADjAsAAnmB8FM': 'Giuseppe - Il re dei sogni (2000)',  # '' id 90942
    'AgADSCIAAvwYgFE': 'Kurt & Courtney (1998)',  # '' id 90963
    'AgADdhMAApZnoVA': 'Alien Abduction - Rapimenti alieni (2014)',  # '' id 90964
    'AgADwh8AAiu4mFE': 'Ultimo - Tutto. Live a Tor Vergata (2026)',  # '' id 91040
    'AgADCQsAAtr9cFA': 'Time of Eve (Eve no Jikan) - Film',  # 'Film' -> gruppo 8249
    'AgADewsAAqwR6VI': 'Il mio eroe Topolino (2004)',  # 'Trama:' -> gruppo 10610
    'AgADgwsAAqwR6VI': 'Il mio eroe Pippo (2004)',  # 'Trama:' -> gruppo 10614
    'AgAD-QUAApf76VM': '2012 (2009)',  # '2012' -> gruppo 12871
    'AgADfgwAAl_rOVM': 'Love Is in the Air Episodio 29',  # 'Puntata ep 28 Puntata 29' -> gruppo 21756
    'AgADRgkAAva0QVM': 'Love Is in the Air Episodio 30',  # 'Puntata ep 28 Puntata 30' -> gruppo 21757
    'AgADpw8AAu2NYVM': 'Love Is in the Air Episodio 31',  # 'Puntata ep 28 Puntata 31' -> gruppo 21758
    'AgADQQ4AAu2NaVM': 'Love Is in the Air Episodio 32',  # 'Puntata ep 28 Puntata 32' -> gruppo 21759
    'AgADejAAAoJ5iFM': 'Love Is in the Air Episodio 34',  # 'Puntata ep 33 Puntata 34' -> gruppo 21761
    'AgAD6ggAAnwFqVM': 'Love Is in the Air Episodio 36',  # 'Puntata ep 35 Puntata 36' -> gruppo 21763
    'AgADlg0AApSouVM': 'Love Is in the Air Episodio 37',  # 'Puntata ep 35 Puntata 37' -> gruppo 21764
    'AgADZAkAAtr9wFM': 'Love Is in the Air Episodio 38',  # 'Puntata ep 35 Puntata 38' -> gruppo 21765
    'AgADSwoAAtr9yFM': 'Love Is in the Air Episodio 39',  # 'Puntata ep 35 Puntata 39' -> gruppo 21766
    'AgAD2goAAhIM2FM': 'Love Is in the Air Episodio 40',  # 'Puntata ep 35 Puntata 40' -> gruppo 21767
    'AgADCQwAAtkZ-FM': 'Love Is in the Air Episodio 41',  # 'Puntata ep 35 Puntata 41' -> gruppo 21768
    'AgADqgkAAiORAAFQ': 'Love Is in the Air Episodio 42',  # 'Puntata ep 35 Puntata 42' -> gruppo 21769
    'AgADohoAAiOREFA': 'Love Is in the Air Episodio 43',  # 'Puntata ep 35 Puntata 43' -> gruppo 21770
    'AgAECgACFukYUA': 'Love Is in the Air Episodio 44',  # 'Puntata ep 35 Puntata 44' -> gruppo 21771
    'AgADSgwAAjHAIVA': 'Love Is in the Air Episodio 45',  # 'Puntata ep 35 Puntata 45' -> gruppo 21772
    'AgADtgsAAqrzQVA': 'Love Is in the Air Episodio 46',  # 'Puntata ep 35 Puntata 46' -> gruppo 21773
    'AgADAwwAAjEmSFA': 'Love Is in the Air Episodio 47',  # 'Puntata ep 35 Puntata 47' -> gruppo 21774
    'AgADSAwAAkdZWVA': 'Love Is in the Air Episodio 48',  # 'Puntata ep 35 Puntata 48' -> gruppo 21775
    'AgADqAoAAkdZYVA': 'Love Is in the Air Episodio 49',  # 'Puntata ep 35 Puntata 49' -> gruppo 21776
    'AgADXQ0AAjQHcFA': 'Love Is in the Air Episodio 50',  # 'Puntata ep 35 Puntata 50' -> gruppo 21777
    'AgADzggAAtpFiFA': 'Love Is in the Air Episodio 51',  # 'Puntata ep 35 Puntata 51' -> gruppo 21778
    'AgADNgsAAmqymVA': 'Love Is in the Air Episodio 52',  # 'Puntata ep 35 Puntata 52' -> gruppo 21779
    'AgADSQoAAmqyoVA': 'Love Is in the Air Episodio 53',  # 'Puntata ep 35 Puntata 53' -> gruppo 21780
    'AgADfgsAAiamqVA': 'Love Is in the Air Episodio 54',  # 'Puntata ep 35 Puntata 54' -> gruppo 21781
    'AgADXAoAAgWQsFA': 'Love Is in the Air Episodio 55',  # 'Puntata ep 35 Puntata 55' -> gruppo 21782
    'AgAD8wsAAnLB0VA': 'Love Is in the Air Episodio 56',  # 'Puntata ep 35 Puntata 56' -> gruppo 21783
    'AgAD0wkAAt_i2FA': 'Love Is in the Air Episodio 57',  # 'Puntata ep 35 Puntata 57' -> gruppo 21784
    'AgADigwAAoxN8VA': 'Love Is in the Air Episodio 58',  # 'Puntata ep 35 Puntata 58' -> gruppo 21785
    'AgADnQwAAoxN-VA': 'Love Is in the Air Episodio 59',  # 'Puntata ep 35 Puntata 59' -> gruppo 21786
    'AgADLgkAAl2PAVE': 'Love Is in the Air Episodio 60',  # 'Puntata ep 35 Puntata 60' -> gruppo 21787
    'AgADmwoAAoDFIVE': 'Love Is in the Air Episodio 61',  # 'Puntata ep 35 Puntata 61' -> gruppo 21788
    'AgADEgoAAsI_KFE': 'Love Is in the Air Episodio 62',  # 'Puntata ep 35 Puntata 62' -> gruppo 21789
    'AgADSgoAAsI_MFE': 'Love Is in the Air Episodio 63',  # 'Puntata ep 35 Puntata 63' -> gruppo 21790
    'AgAD8QkAAtHlQFE': 'Love Is in the Air Episodio 64',  # 'Puntata ep 35 Puntata 64' -> gruppo 21791
    'AgADBAoAAlEYSFE': 'Love Is in the Air Episodio 65',  # 'Puntata ep 35 Puntata 65' -> gruppo 21792
    'AgADnwsAAie_aVE': 'Love Is in the Air Episodio 66',  # 'Puntata ep 35 Puntata 66' -> gruppo 21793
    'AgADnwkAAie_cVE': 'Love Is in the Air Episodio 67',  # 'Puntata ep 35 Puntata 67' -> gruppo 21794
    'AgADlwoAAnsseVE': 'Love Is in the Air Episodio 68',  # 'Puntata ep 35 Puntata 68' -> gruppo 21795
    'AgAD7AkAAof_kFE': 'Love Is in the Air Episodio 69',  # 'Puntata ep 35 Puntata 69' -> gruppo 21796
    'AgAD_wkAAof_kFE': 'Love Is in the Air Episodio 70',  # 'Puntata ep 35 Puntata 70' -> gruppo 21797
    'AgADzBIAAleCsFE': 'Love Is in the Air Episodio 71',  # 'Puntata ep 35 Puntata 71' -> gruppo 21798
    'AgADnAoAAhVdwFE': 'Love Is in the Air Episodio 72',  # 'Puntata ep 35 Puntata 72' -> gruppo 21799
    'AgADFQoAAhVdyFE': 'Love Is in the Air Episodio 73',  # 'Puntata ep 35 Puntata 73' -> gruppo 21800
    'AgADuAsAAkMO0VE': 'Love Is in the Air Episodio 74',  # 'Puntata ep 35 Puntata 74' -> gruppo 21801
    'AgADtAwAAnAr4FE': 'Love Is in the Air Episodio 75',  # 'Puntata ep 35 Puntata 75' -> gruppo 21802
    'AgADMAoAAsZmAAFS': 'Love Is in the Air Episodio 76',  # 'Puntata ep 35 Puntata 76' -> gruppo 21803
    'AgADogoAAsZmCFI': 'Love Is in the Air Episodio 77',  # 'Puntata ep 35 Puntata 77' -> gruppo 21804
    'AgADcwwAAgPBEFI': 'Love Is in the Air Episodio 78',  # 'Puntata ep 35 Puntata 78' -> gruppo 21805
    'AgADkwoAAkJSIFI': 'Love Is in the Air Episodio 79',  # 'Puntata ep 35 Puntata 79' -> gruppo 21806
    'AgADiw0AAkJSKFI': 'Love Is in the Air Episodio 80',  # 'Puntata ep 35 Puntata 80' -> gruppo 21807
    'AgADLQwAApMHMVI': 'Love Is in the Air Episodio 81',  # 'Puntata ep 35 Puntata 81' -> gruppo 21808
    'AgADNQ0AAgVUSFI': 'Love Is in the Air Episodio 82',  # 'Puntata ep 35 Puntata 82' -> gruppo 21809
    'AgADYwoAAsNqUVI': 'Love Is in the Air Episodio 83',  # 'Puntata ep 35 Puntata 83' -> gruppo 21810
    'AgADewgAAqTwWVI': 'Love Is in the Air Episodio 84',  # 'Puntata ep 35 Puntata 84' -> gruppo 21811
    'AgADIgsAAqTwaVI': 'Love Is in the Air Episodio 85',  # 'Puntata ep 35 Puntata 85' -> gruppo 21812
    'AgADcQoAAjlmcVI': 'Love Is in the Air Episodio 86',  # 'Puntata ep 35 Puntata 86' -> gruppo 21813
    'AgAD_wkAAiEmeFI': 'Love Is in the Air Episodio 87',  # 'Puntata ep 35 Puntata 87' -> gruppo 21814
    'AgAECgACISZ4Ug': 'Love Is in the Air Episodio 88',  # 'Puntata ep 35 Puntata 88' -> gruppo 21815
    'AgADkAwAAnTueFM': 'Love Is in the Air Episodio 183',  # 'Puntata ep 182 Puntata 183' -> gruppo 21911
    'AgADTQoAArttgFM': 'Love Is in the Air Episodio 184',  # 'Puntata ep 182 Puntata 184' -> gruppo 21912
    'AgADZwkAAh-EiFM': 'Love Is in the Air Episodio 185',  # 'Puntata ep 182 Puntata 185' -> gruppo 21913
    'AgADOw0AAh-EmFM': 'Love Is in the Air Episodio 186',  # 'Puntata ep 182 Puntata 186' -> gruppo 21914
    'AgADwAwAAgJLqVM': 'Love Is in the Air Episodio 187',  # 'Puntata ep 182 Puntata 187' -> gruppo 21915
    'AgADTgoAAkt0wVM': 'Love Is in the Air Episodio 188',  # 'Puntata ep 182 Puntata 188' -> gruppo 21916
    'AgADNAsAApA0yVM': 'Love Is in the Air Episodio 189',  # 'Puntata ep 182 Puntata 189' -> gruppo 21917
    'AgADqgwAApA00VM': 'Love Is in the Air Episodio 190',  # 'Puntata ep 182 Puntata 190' -> gruppo 21918
    'AgADWRAAAquw4VM': 'Love Is in the Air Episodio 191',  # 'Puntata ep 182 Puntata 191' -> gruppo 21919
    'AgADzQoAAkeq6VM': 'Love Is in the Air Episodio 192',  # 'Puntata ep 182 Puntata 192' -> gruppo 21920
    'AgADOAwAAnKfCFA': 'Love Is in the Air Episodio 193',  # 'Puntata ep 182 Puntata 193' -> gruppo 21921
    'AgAD9wgAAnKfEFA': 'Love Is in the Air Episodio 194',  # 'Puntata ep 182 Puntata 194' -> gruppo 21922
    'AgADLQ4AAmzfIVA': 'Love Is in the Air Episodio 195',  # 'Puntata ep 182 Puntata 195' -> gruppo 21923
    'AgADfwsAAvtOMVA': 'Love Is in the Air Episodio 196',  # 'Puntata ep 182 Puntata 196' -> gruppo 21924
    'AgADOQgAAjjV-VE': 'Supercar 4x06',  # 'Stagione ( stagione 4) ep 6' -> gruppo 24594
    'AgADbwgAAj8VMFE': "L'ultimo combattimento di Chen - Bruce Lee",  # 'Trama:' -> gruppo 24888
    'AgADhgcAAqHrUFM': 'La Signora in Rosa Episodio 107',  # '¹07' -> gruppo 25855
    'AgADxwcAAqHrYFM': 'La Signora in Rosa Episodio 108',  # '¹07 108' -> gruppo 25856
    'AgADLggAArG5aVM': 'La Signora in Rosa Episodio 109',  # '¹07 109' -> gruppo 25857
    'AgADAQoAAqU8cFM': 'La Signora in Rosa Episodio 110',  # '¹07 110' -> gruppo 25858
    'AgADuAgAAqU8gFM': 'La Signora in Rosa Episodio 111',  # '¹07 111' -> gruppo 25859
    'AgADegcAAqJngVM': 'La Signora in Rosa Episodio 112',  # '¹07 112' -> gruppo 25860
    'AgADqAoAAvTJmFM': 'La Signora in Rosa Episodio 113',  # '¹07 113' -> gruppo 25861
    'AgADRAgAAvTJoFM': 'La Signora in Rosa Episodio 114',  # '¹07 114' -> gruppo 25862
    'AgADEwkAAnIPqVM': 'La Signora in Rosa Episodio 115',  # '¹07 115' -> gruppo 25863
    'AgADLQgAAod9uVM': 'La Signora in Rosa Episodio 116',  # '¹07 116' -> gruppo 25864
    'AgADXwgAAod9uVM': 'La Signora in Rosa Episodio 117',  # '¹07 117' -> gruppo 25865
    'AgADAggAAl7msVE': 'La Signora in Rosa Episodio 118',  # '¹07 118' -> gruppo 25866
    'AgADcQcAAi-vuFE': 'La Signora in Rosa Episodio 119',  # '¹07 119' -> gruppo 25867
    'AgADdgcAAi-vuFE': 'La Signora in Rosa Episodio 120',  # '¹07 120' -> gruppo 25868
    'AgADigYAAi-vwFE': 'La Signora in Rosa Episodio 121',  # '¹07 121' -> gruppo 25869
    'AgADjQYAAi-vwFE': 'La Signora in Rosa Episodio 122',  # '¹07 122' -> gruppo 25870
    'AgADjwYAAi-vwFE': 'La Signora in Rosa Episodio 123',  # '¹07 123' -> gruppo 25871
    'AgADpgYAAi-vwFE': 'La Signora in Rosa Episodio 124',  # '¹07 124' -> gruppo 25872
    'AgADtwYAAi-vwFE': 'La Signora in Rosa Episodio 125',  # '¹07 125' -> gruppo 25873
    'AgAD0ggAAus_wVE': 'La Signora in Rosa Episodio 126',  # '¹07 126' -> gruppo 25874
    'AgAD2ggAAus_wVE': 'La Signora in Rosa Episodio 127',  # '¹07 127' -> gruppo 25875
    'AgAD6AgAAus_wVE': 'La Signora in Rosa Episodio 128',  # '¹07 128' -> gruppo 25876
    'AgADNAcAAvjr2VE': 'La Signora in Rosa Episodio 129',  # '¹07 129' -> gruppo 25877
    'AgADNwcAAvjr2VE': 'La Signora in Rosa Episodio 130',  # '¹07 130' -> gruppo 25878
    'AgADQQcAAvjr2VE': 'La Signora in Rosa Episodio 131',  # '¹07 131' -> gruppo 25879
    'AgADTgcAAvjr2VE': 'La Signora in Rosa Episodio 132',  # '¹07 132' -> gruppo 25880
    'AgADUAcAAvjr2VE': 'La Signora in Rosa Episodio 133',  # '¹07 133' -> gruppo 25881
    'AgADUgcAAvjr2VE': 'La Signora in Rosa Episodio 134',  # '¹07 134' -> gruppo 25882
    'AgADVgcAAvjr2VE': 'La Signora in Rosa Episodio 135',  # '¹07 135' -> gruppo 25883
    'AgADJAgAAvjr4VE': 'La Signora in Rosa Episodio 136',  # '¹07 136' -> gruppo 25884
    'AgADMwgAAvjr4VE': 'La Signora in Rosa Episodio 137',  # '¹07 137' -> gruppo 25885
    'AgADNQgAAvjr4VE': 'La Signora in Rosa Episodio 138',  # '¹07 138' -> gruppo 25886
    'AgADWgoAAjPF4FE': 'La Signora in Rosa Episodio 139',  # '¹07 139' -> gruppo 25887
    'AgADbgoAAjPF4FE': 'La Signora in Rosa Episodio 140',  # '¹07 140' -> gruppo 25888
    'AgADcgoAAjPF4FE': 'La Signora in Rosa Episodio 141',  # '¹07 141' -> gruppo 25889
    'AgADdQoAAjPF4FE': 'La Signora in Rosa Episodio 142',  # '¹07 142' -> gruppo 25890
    'AgADdgoAAjPF4FE': 'La Signora in Rosa Episodio 143',  # '¹07 143' -> gruppo 25891
    'AgADdwoAAjPF4FE': 'La Signora in Rosa Episodio 144',  # '¹07 144' -> gruppo 25892
    'AgADeAoAAjPF4FE': 'La Signora in Rosa Episodio 145',  # '¹07 145' -> gruppo 25893
    'AgADXwcAAjPF6FE': 'La Signora in Rosa Episodio 146',  # '¹07 146' -> gruppo 25894
    'AgADZQcAAjPF6FE': 'La Signora in Rosa Episodio 147',  # '¹07 147' -> gruppo 25895
    'AgADaAcAAjPF6FE': 'La Signora in Rosa Episodio 148',  # '¹07 148' -> gruppo 25896
    'AgADdAcAAjPF6FE': 'La Signora in Rosa Episodio 149',  # '¹07 149' -> gruppo 25897
    'AgADnAcAAjPF6FE': 'La Signora in Rosa Episodio 150',  # '¹07 150' -> gruppo 25898
    'AgADoAcAAjPF6FE': 'La Signora in Rosa Episodio 151',  # '¹07 151' -> gruppo 25899
    'AgADowcAAjPF6FE': 'La Signora in Rosa Episodio 152',  # '¹07 152' -> gruppo 25900
    'AgADpAcAAjPF6FE': 'La Signora in Rosa Episodio 153',  # '¹07 153' -> gruppo 25901
    'AgADpQcAAjPF6FE': 'La Signora in Rosa Episodio 154',  # '¹07 154' -> gruppo 25902
    'AgADpwcAAjPF6FE': 'La Signora in Rosa Episodio 155',  # '¹07 155' -> gruppo 25903
    'AgADrAcAAjPF6FE': 'La Signora in Rosa Episodio 156',  # '¹07 156' -> gruppo 25904
    'AgADrgcAAjPF6FE': 'La Signora in Rosa Episodio 157',  # '¹07 157' -> gruppo 25905
    'AgADrwcAAjPF6FE': 'La Signora in Rosa Episodio 158',  # '¹07 158' -> gruppo 25906
    'AgADsAcAAjPF6FE': 'La Signora in Rosa Episodio 159',  # '¹07 159' -> gruppo 25907
    'AgADsgcAAjPF6FE': 'La Signora in Rosa Episodio 160',  # '¹07 160' -> gruppo 25908
    'AgADtwcAAjPF6FE': 'La Signora in Rosa Episodio 161',  # '¹07 161' -> gruppo 25909
    'AgADvgcAAjPF6FE': 'La Signora in Rosa Episodio 162',  # '¹07 162' -> gruppo 25910
    'AgADwAcAAjPF6FE': 'La Signora in Rosa Episodio 163',  # '¹07 163' -> gruppo 25911
    'AgADxAcAAjPF6FE': 'La Signora in Rosa Episodio 164',  # '¹07 164' -> gruppo 25912
    'AgADxgcAAjPF6FE': 'La Signora in Rosa Episodio 165',  # '¹07 165' -> gruppo 25913
    'AgADzQcAAjPF6FE': 'La Signora in Rosa Episodio 166',  # '¹07 166' -> gruppo 25914
    'AgAD2gcAAjPF6FE': 'La Signora in Rosa Episodio 167',  # '¹07 167' -> gruppo 25915
    'AgAD3QcAAjPF6FE': 'La Signora in Rosa Episodio 168',  # '¹07 168' -> gruppo 25916
    'AgAD3wcAAjPF6FE': 'La Signora in Rosa Episodio 169',  # '¹07 169' -> gruppo 25917
    'AgAD5QcAAjPF6FE': 'La Signora in Rosa Episodio 170',  # '¹07 170' -> gruppo 25918
    'AgADBwcAAvIz-FE': 'La Signora in Rosa Episodio 171',  # '¹07 171' -> gruppo 25919
    'AgADoQ8AAg3PAVI': 'La Signora in Rosa Episodio 172',  # '¹07 172' -> gruppo 25920
    'AgADGwkAAg3PCVI': 'La Signora in Rosa Episodio 173',  # '¹07 173' -> gruppo 25921
    'AgADRQoAAk9LGFI': 'La Signora in Rosa Episodio 174',  # '¹07 174' -> gruppo 25922
    'AgADNggAAh21KFI': 'La Signora in Rosa Episodio 175',  # '¹07 175' -> gruppo 25923
    'AgADEwgAAh21MFI': 'La Signora in Rosa Episodio 176',  # '¹07 176' -> gruppo 25924
    'AgADYQkAAj3IOVI': 'La Signora in Rosa Episodio 177',  # '¹07 177' -> gruppo 25925
    'AgADLwwAAu8b8VA': 'Il Mio Amico Patrasche - Sigla',  # 'Sigla' -> gruppo 30168
    'AgADtwsAAlNz-FA': 'The Lion Guard 1x06',  # 'Stagione 1 episodio.' -> gruppo 30265
    'AgADwAsAAlNz-FA': 'The Lion Guard 1x14',  # 'Stagione 1 episodio.' -> gruppo 30273
    'AgADlwgAAgFXGVE': '1408 (2007)',  # '1408' -> gruppo 31003
    'AgADmwoAAoQaIVE': '[Ep. Sub. Ita] Chapelwaite 1x01 Blood calls Blood',  # '[Ep. Sub.' -> gruppo 31632
    'AgADxQkAAkkKMFE': '[Ep. Sub. Ita] Chapelwaite 1x02 Memento mori',  # '[Ep. Sub.' -> gruppo 31633
    'AgADwg4AAlQGeVE': '[Ep. Sub. Ita] Chapelwaite 1x04 The promised',  # '[Ep. Sub.' -> gruppo 31635
    'AgADFgkAAt15AVI': '[Ep. sub. Ita] Chapelwaite 1x05 The prophet',  # '[Ep. sub.' -> gruppo 31636
    'AgADuwcAAs2sWFI': '[Ep. Sub. Ita] Chapelwaite 1x06 The offer',  # '[Ep. Sub.' -> gruppo 31637
    'AgADKQsAAuglaFM': '[Ep. Sub. Ita] Chapelwaite 1x08',  # '[Ep. Sub.' -> gruppo 31639
    'AgADKgsAAuglaFM': '[Ep. Sub. Ita] Chapelwaite 1x09',  # '[Ep. Sub.' -> gruppo 31640
    'AgADqQgAApYKeFM': '[Ep. Sub. Ita] Chapelwaite 1x10 (FINE)',  # '[Ep. Sub.' -> gruppo 31641
    'AgADZQMAAgxMwVM': 'Yona - La Principessa Scarlatta - Special Sub Ita',  # '#Special' -> gruppo 34050
    'AgAD6AwAAhAKgVM': 'Gakeen - Sigla giapponese',  # 'Sigla giapponese' -> gruppo 37801
    'AgADQREAAuBQGFA': 'Coop & Cami (2018) 2x01',  # 'SECONDA STAGIONE Episodio 1' -> gruppo 39962
    'AgADQhEAAuBQGFA': 'Coop & Cami (2018) 2x02',  # 'SECONDA STAGIONE Episodio 2' -> gruppo 39963
    'AgADQxEAAuBQGFA': 'Coop & Cami (2018) 2x03',  # 'SECONDA STAGIONE Episodio 3' -> gruppo 39964
    'AgADRBEAAuBQGFA': 'Coop & Cami (2018) 2x04',  # 'SECONDA STAGIONE Episodio 4' -> gruppo 39965
    'AgADRREAAuBQGFA': 'Coop & Cami (2018) 2x05',  # 'SECONDA STAGIONE Episodio 5' -> gruppo 39966
    'AgADRhEAAuBQGFA': 'Coop & Cami (2018) 2x06',  # 'SECONDA STAGIONE Episodio 6' -> gruppo 39967
    'AgADSREAAuBQGFA': 'Coop & Cami (2018) 2x07',  # 'SECONDA STAGIONE Episodio 7' -> gruppo 39968
    'AgADVBEAAuBQGFA': 'Coop & Cami (2018) 2x08',  # 'SECONDA STAGIONE Episodio 8' -> gruppo 39969
    'AgADVhEAAuBQGFA': 'Coop & Cami (2018) 2x09',  # 'SECONDA STAGIONE Episodio 9' -> gruppo 39970
    'AgADWBEAAuBQGFA': 'Coop & Cami (2018) 2x10',  # 'SECONDA STAGIONE Episodio 10' -> gruppo 39971
    'AgADYBEAAuBQGFA': 'Coop & Cami (2018) 2x11',  # 'SECONDA STAGIONE Episodio 11' -> gruppo 39972
    'AgADahEAAuBQGFA': 'Coop & Cami (2018) 2x12',  # 'SECONDA STAGIONE Episodio 12' -> gruppo 39973
    'AgADaxEAAuBQGFA': 'Coop & Cami (2018) 2x13',  # 'SECONDA STAGIONE Episodio 13' -> gruppo 39974
    'AgADbBEAAuBQGFA': 'Coop & Cami (2018) 2x14',  # 'SECONDA STAGIONE Episodio 14' -> gruppo 39975
    'AgADbREAAuBQGFA': 'Coop & Cami (2018) 2x15',  # 'SECONDA STAGIONE Episodio 15' -> gruppo 39976
    'AgADbxEAAuBQGFA': 'Coop & Cami (2018) 2x16',  # 'SECONDA STAGIONE Episodio 16' -> gruppo 39977
    'AgADcBEAAuBQGFA': 'Coop & Cami (2018) 2x17',  # 'SECONDA STAGIONE Episodio 17' -> gruppo 39978
    'AgADcxEAAuBQGFA': 'Coop & Cami (2018) 2x18',  # 'SECONDA STAGIONE Episodio 18' -> gruppo 39979
    'AgADdBEAAuBQGFA': 'Coop & Cami (2018) 2x19',  # 'SECONDA STAGIONE Episodio 19' -> gruppo 39980
    'AgADdREAAuBQGFA': 'Coop & Cami (2018) 2x20',  # 'SECONDA STAGIONE Episodio 20' -> gruppo 39981
    'AgADcQ0AAkRrKFA': 'Coop & Cami (2018) 2x21',  # 'SECONDA STAGIONE Episodio 21' -> gruppo 39982
    'AgADcg0AAkRrKFA': 'Coop & Cami (2018) 2x22',  # 'SECONDA STAGIONE Episodio 22' -> gruppo 39983
    'AgADdA0AAkRrKFA': 'Coop & Cami (2018) 2x23',  # 'SECONDA STAGIONE Episodio 23' -> gruppo 39984
    'AgADdQ0AAkRrKFA': 'Coop & Cami (2018) 2x24',  # 'SECONDA STAGIONE Episodio 24' -> gruppo 39985
    'AgADdg0AAkRrKFA': 'Coop & Cami (2018) 2x25',  # 'SECONDA STAGIONE Episodio 25' -> gruppo 39986
    'AgADeA0AAkRrKFA': 'Coop & Cami (2018) 2x26',  # 'SECONDA STAGIONE Episodio 26' -> gruppo 39987
    'AgADeQ0AAkRrKFA': 'Coop & Cami (2018) 2x27',  # 'SECONDA STAGIONE Episodio 27' -> gruppo 39988
    'AgADeg0AAkRrKFA': 'Coop & Cami (2018) 2x28',  # 'SECONDA STAGIONE Episodio 28 FINE' -> gruppo 39989
    'AgADSw4AAowSeFA': 'LEGO Jurassic World - The Secret Exhibit - Parte 1',  # 'Parte 1' -> gruppo 40404
    'AgADiQ4AAowSeFA': 'LEGO Jurassic World - The Secret Exhibit - Parte 2',  # 'Parte 2' -> gruppo 40405
    'AgADzhEAAoq6YFA': 'Hulk e gli Agenti S.M.A.S.H. 1x00 Speciale',  # 'Stagione 1×00 per wikipedia è messo come episodio 26 ma è uno speciale' -> gruppo 46041
    'AgADxgcAAv_LgFM': 'Hurricane Polimar - Sigla',  # 'sigla!' -> gruppo 46806
    'AgADhw8AAiBE8VM': "C'era una volta l'uomo - Sigla",  # 'Sigla' -> gruppo 46981
    'AgADhQ4AAiwR-VM': "Viaggio ai confini dell'universo - Sigla",  # 'Sigla' -> gruppo 47011
    'AgADqQ4AAgNOgFI': 'Silver Surfer 1x12',  # 'Stagione 1 wp.11 Stagione 1 Episodio 12' -> gruppo 49883
    'AgAD3Q4AAgNOgFI': 'Silver Surfer 1x13',  # 'Stagione 1 wp.11 Stagione 1 Episodio 13' -> gruppo 49884
    'AgADOgUAAoIfwFI': '300 (2006) - Prima parte',  # 'Prima parte' -> gruppo 51453
    'AgAD7wEAAtA_gEc': 'E noi come stronzi rimanemmo a guardare (2021)',  # '' -> gruppo 53154
    'AgADlggAAtSL0FA': 'Given - Film',  # 'Film' -> gruppo 59361
    'AgADDwsAAunMkVE': 'Given - Ova',  # 'Ova' -> gruppo 59362
    'AgADlAkAAt_x2FI': 'Californication 1x01 Sesso e letteratura',  # 'Ep.' -> gruppo 61496
    'AgADlgkAAt_x2FI': 'Californication 1x02 Invito a cena con delitto',  # 'Ep.' -> gruppo 61497
    'AgADlwkAAt_x2FI': 'Californication 1x03 Quadri giusti e cani sbagliati',  # 'Ep.' -> gruppo 61498
    'AgADwAgAAt_x4FI': 'Californication 1x04 Serata per amanti',  # 'Ep.' -> gruppo 61499
    'AgAD0wgAAt_x4FI': 'Californication 1x05 Cosa può fare la lingua!',  # 'Ep.' -> gruppo 61500
    'AgAD5wgAAt_x4FI': "Californication 1x06 L'assenzio scalda il cuore",  # 'Ep.' -> gruppo 61501
    'AgAD6ggAAt_x4FI': 'Californication 1x07 Ragazze, pausa!',  # 'Ep.' -> gruppo 61502
    'AgAD8ggAAt_x4FI': 'Californication 1x08 Figlio della California',  # 'Ep.' -> gruppo 61503
    'AgADRwcAAuhs6VI': 'Californication 1x09 Lurido lucro!',  # 'Ep.' -> gruppo 61504
    'AgADTAcAAuhs6VI': 'Californication 1x10 Triangolo diabolico',  # 'Ep.' -> gruppo 61505
    'AgADXAcAAuhs6VI': 'Californication 1x11 Cambia pagina',  # 'Ep.' -> gruppo 61506
    'AgADcAcAAuhs6VI': 'Californication 1x12 Ultimo valzer',  # 'Ep.' -> gruppo 61507
    'AgADnQcAAuhs6VI': 'Californication 2x01 Lapsus linguae',  # 'Ep.' -> gruppo 61509
    'AgADqQcAAuhs6VI': 'Californication 2x02 Il grande Ashby',  # 'Ep.' -> gruppo 61510
    'AgADvAcAAuhs6VI': 'Californication 2x03 Peccato che sia una sgualdrina',  # 'Ep.' -> gruppo 61511
    'AgADGQgAAuhs6VI': 'Californication 2x04 Invito a cena con bebè',  # 'Ep.' -> gruppo 61512
    'AgADlQoAAs728FI': 'Californication 2x05 Vaginatown',  # 'Ep.' -> gruppo 61513
    'AgADsAoAAs728FI': 'Californication 2x06 Una controfigura per Daisy',  # 'Ep.' -> gruppo 61514
    'AgADxAoAAs728FI': 'Californication 2x07 Dentro la solitudine',  # 'Ep.' -> gruppo 61515
    'AgAD2QoAAs728FI': 'Californication 2x08 Su e giù per Beverly Hills',  # 'Ep.' -> gruppo 61516
    'AgADjQkAAs72-FI': 'Californication 2x09 Il gioco delle coppie',  # 'Ep.' -> gruppo 61517
    'AgADngkAAs72-FI': "Californication 2x10 Nell'utero",  # 'Ep.' -> gruppo 61518
    'AgADoAkAAs72-FI': 'Californication 2x11 Un blues da Laurel Canyon',  # 'Ep.' -> gruppo 61519
    'AgADowkAAs72-FI': 'Californication 2x12 La piccola morte',  # 'Ep.' -> gruppo 61520
    'AgADAgoAAs72-FI': 'Californication 3x01 Mi manchi',  # 'Ep.' -> gruppo 61522
    'AgADYggAAmmyCFM': 'Californication 3x02 Terra di stupri e miele',  # 'Ep.' -> gruppo 61523
    'AgADeggAAmmyCFM': 'Californication 3x03 Verità e sciocchezze',  # 'Ep.' -> gruppo 61524
    'AgADugcAAmmyEFM': 'Californication 3x04 Talenti sprecati',  # 'Ep.' -> gruppo 61525
    'AgADuwcAAmmyEFM': 'Californication 3x05 Perdigiorno',  # 'Ep.' -> gruppo 61526
    'AgADvAcAAmmyEFM': 'Californication 3x06 Quarta parete',  # 'Ep.' -> gruppo 61527
    'AgADvgcAAmmyEFM': 'Californication 3x07 Così stanno le cose',  # 'Ep.' -> gruppo 61528
    'AgADvwcAAmmyEFM': "Californication 3x08 L'appartamento",  # 'Ep.' -> gruppo 61529
    'AgADwAcAAmmyEFM': 'Californication 3x09 Il cattivo maestro',  # 'Ep.' -> gruppo 61530
    'AgADwQcAAmmyEFM': 'Californication 3x10 Un inferno di città',  # 'Ep.' -> gruppo 61531
    'AgADwgcAAmmyEFM': 'Californication 3x11 Andirivieni',  # 'Ep.' -> gruppo 61532
    'AgADwwcAAmmyEFM': 'Californication 3x12 Mea Culpa',  # 'Ep.' -> gruppo 61533
    'AgADNQgAAhC0EVM': 'Californication 4x01 Messo al bando',  # 'Ep.' -> gruppo 61535
    'AgADOAgAAhC0EVM': 'Californication 4x02 Soluzione suicida',  # 'Ep.' -> gruppo 61536
    'AgADOggAAhC0EVM': 'Californication 4x03 Casa dolce casa',  # 'Ep.' -> gruppo 61537
    'AgADPAgAAhC0EVM': 'Californication 4x04 Roba da scimmie',  # 'Ep.' -> gruppo 61538
    'AgADPQgAAhC0EVM': 'Californication 4x05 Fermo immagine',  # 'Ep.' -> gruppo 61539
    'AgADPwgAAhC0EVM': 'Californication 4x06 Avvocati, pistole e soldi',  # 'Ep.' -> gruppo 61540
    'AgADVQgAAhC0GVM': 'Californication 4x07 Il nuovo avvocato',  # 'Ep.' -> gruppo 61541
    'AgADVggAAhC0GVM': 'Californication 4x08 Ciak, si gira!',  # 'Ep.' -> gruppo 61542
    'AgADrAUAAqaeKFM': "Californication 4x09 Un'altra giornata perfetta",  # 'Ep.' -> gruppo 61543
    'AgADrgUAAqaeKFM': 'Californication 4x10 Il processo',  # 'Ep.' -> gruppo 61544
    'AgADsAUAAqaeKFM': "Californication 4x11 L'ultima cena",  # 'Ep.' -> gruppo 61545
    'AgADsQUAAqaeKFM': 'Californication 4x12 ...E giustizia per tutti',  # 'Ep.' -> gruppo 61546
    'AgAD2wUAAqaeKFM': 'Californication 5x01 New York-Los Angeles',  # 'Ep.' -> gruppo 61548
    'AgADrgkAAqaeMFM': 'Californication 5x02 Samurai Apocalypse',  # 'Ep.' -> gruppo 61549
    'AgADtwgAAmzYQVM': 'Californication 5x03 Una tata molto speciale',  # 'Ep.' -> gruppo 61550
    'AgADshIAAjPs6FI': 'Californication 5x04 Una cena piccante',  # 'Ep.' -> gruppo 61551
    'AgADwggAAmzYQVM': 'Californication 5x05 La ronda',  # 'Ep.' -> gruppo 61553
    'AgADyQgAAmzYQVM': "Californication 5x06 Canzone d'amore",  # 'Ep.' -> gruppo 61554
    'AgADGAgAAp-DaVM': 'Californication 5x07 Vecchie abitudini',  # 'Ep.' -> gruppo 61555
    'AgADQQgAAp-DaVM': 'Californication 5x08 La sceneggiatura di Tyler',  # 'Ep.' -> gruppo 61556
    'AgADYQgAAp-DaVM': 'Californication 5x09 Viva il cinema',  # 'Ep.' -> gruppo 61557
    'AgADZAgAAp-DaVM': 'Californication 5x10 Tradimenti',  # 'Ep.' -> gruppo 61558
    'AgADIAkAAp-DaVM': 'Californication 5x11 Festa a sorpresa',  # 'Ep.' -> gruppo 61559
    'AgADMAkAAp-DaVM': "Californication 5x12 L'inferno non è poi così male",  # 'Ep.' -> gruppo 61560
    'AgADPAkAAp-DaVM': 'Californication 6x01 Imperdonabile',  # 'Ep.' -> gruppo 61562
    'AgAD5wgAAp-DcVM': 'Californication 6x02 Terapia di gruppo',  # 'Ep.' -> gruppo 61563
    'AgAD6QgAAp-DcVM': 'Californication 6x03 Morte di una rockstar',  # 'Ep.' -> gruppo 61564
    'AgADkwkAAp-DcVM': 'Californication 6x04 A rotta di collo',  # 'Ep.' -> gruppo 61565
    'AgADlAkAAp-DcVM': 'Californication 6x05 Rock e un posto scomodo',  # 'Ep.' -> gruppo 61566
    'AgADlQkAAp-DcVM': 'Californication 6x06 Tra le nuvole',  # 'Ep.' -> gruppo 61567
    'AgADIAgAAp-DeVM': 'Californication 6x07 The dope show',  # 'Ep.' -> gruppo 61568
    'AgADxQgAAhIpcFM': 'Californication 6x08 Tutti bravi a criticare',  # 'Ep.' -> gruppo 61569
    'AgADDQcAAhIpgFM': 'Californication 6x09 Il ritorno di Eddie Nero',  # 'Ep.' -> gruppo 61570
    'AgADFgcAAhIpgFM': 'Californication 6x10 Fede Cieca',  # 'Ep.' -> gruppo 61571
    'AgADrBIAAjPs6FI': 'Californication 6x11 Redimere Atticus',  # 'Ep.' -> gruppo 61572
    'AgADrRIAAjPs6FI': 'Californication 6x12 Mi libererò dai miei mostri',  # 'Ep.' -> gruppo 61573
    'AgADLwgAAolKgVM': 'Californication 7x01 Levon',  # 'Ep.' -> gruppo 61575
    'AgADVwkAAolKiVM': 'Californication 7x02 Julia',  # 'Ep.' -> gruppo 61576
    'AgADZAkAAolKiVM': 'Californication 7x03 Tale padre tale figlio',  # 'Ep.' -> gruppo 61577
    'AgADaQkAAolKiVM': 'Californication 7x04 Membri',  # 'Ep.' -> gruppo 61578
    'AgADMgcAAtOIoVM': "Californication 7x05 L'iniziazione",  # 'Ep.' -> gruppo 61579
    'AgADMwcAAtOIoVM': "Californication 7x06 Calcio d'inizio",  # 'Ep.' -> gruppo 61580
    'AgADvwoAAoCd2FE': 'Californication 7x07 Sorridi',  # 'Ep.' -> gruppo 61581
    'AgADNhIAAjPs6FI': 'Californication 7x12',  # 'Ep.' -> gruppo 61586
    'AgADeAgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x11 Pallottola mascherata',  # 'Ep.' -> gruppo 62756
    'AgADewgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x12 La vedova nera',  # 'Ep.' -> gruppo 62757
    'AgADiAgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x13 Scacco matto',  # 'Ep.' -> gruppo 62758
    'AgADkQgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x14 Doppio gioco',  # 'Ep.' -> gruppo 62759
    'AgADlwgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x15 Schiavi e padroni',  # 'Ep.' -> gruppo 62760
    'AgADnAgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x16 La donna condannata',  # 'Ep.' -> gruppo 62761
    'AgADoAgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x17 Ferite e cicatrici',  # 'Ep.' -> gruppo 62762
    'AgADoggAAjsKmFI': "I segreti di Twin Peaks (1941) 2x18 Sulle ali dell'amore",  # 'Ep.' -> gruppo 62763
    'AgADpQgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x19 Variazioni e relazioni',  # 'Ep.' -> gruppo 62764
    'AgADqwgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x20 Il sentiero per la Loggia Nera',  # 'Ep.' -> gruppo 62765
    'AgADrwgAAjsKmFI': 'I segreti di Twin Peaks (1941) 2x21 Miss Twin Peask',  # 'Ep.' -> gruppo 62766
    'AgADQQwAAttVkFE': 'I segreti di Twin Peaks (1941) 2x22 Oltre la vita e la morte',  # 'Ep.' -> gruppo 62767
    'AgADzAgAAjsKmFI': 'I segreti di Twin Peaks 3x02 Il ritorno - Le stelle ruotano e il tempo presenta se stesso',  # 'Ep.' -> gruppo 62770
    'AgADzwgAAjsKmFI': 'I segreti di Twin Peaks 3x03 Il ritorno - Chiedi aiuto',  # 'Ep.' -> gruppo 62771
    'AgAD0AgAAjsKmFI': 'I segreti di Twin Peaks 3x04 Il ritorno - ...riaffiorano molti ricordi',  # 'Ep.' -> gruppo 62772
    'AgAD0QgAAjsKmFI': 'I segreti di Twin Peaks 3x05 Il ritorno - Fascicoli',  # 'Ep.' -> gruppo 62773
    'AgAD6gkAAjsKoFI': 'I segreti di Twin Peaks 3x06 Il ritorno - Non morire',  # 'Ep.' -> gruppo 62774
    'AgADAQoAAjsKoFI': "I segreti di Twin Peaks 3x07 Il ritorno - C'è un cadavere eccome",  # 'Ep.' -> gruppo 62775
    'AgADEAoAAjsKoFI': 'I segreti di Twin Peaks 3x08 Il ritorno - Hai da accendere?',  # 'Ep.' -> gruppo 62776
    'AgADQwwAAttVkFE': 'I segreti di Twin Peaks 3x09 Il ritorno - Questa è la sedia',  # 'Ep.' -> gruppo 62777
    'AgADLwoAAjsKoFI': "I segreti di Twin Peaks 3x10 Il ritorno - Laura è l'unica",  # 'Ep.' -> gruppo 62778
    'AgADNQoAAjsKoFI': "I segreti di Twin Peaks 3x11 Il ritorno - C'è il fuoco nel posto in cui stai andando",  # 'Ep.' -> gruppo 62779
    'AgADNgoAAjsKoFI': "I segreti di Twin Peaks 3x12 Il ritorno - Let's rock",  # 'Ep.' -> gruppo 62780
    'AgADZQgAAmm_oFI': 'I segreti di Twin Peaks 3x13 Il ritorno - Quale sarebbe la storia, Charlie?',  # 'Ep.' -> gruppo 62781
    'AgADZwgAAmm_oFI': 'I segreti di Twin Peaks 3x14 Il ritorno - Siamo come il sognatore',  # 'Ep.' -> gruppo 62782
    'AgADaAgAAmm_oFI': 'I segreti di Twin Peaks 3x15 Il ritorno - Paura di lasciarsi andare',  # 'Ep.' -> gruppo 62783
    'AgADxgcAAmm_qFI': 'I segreti di Twin Peaks 3x16 Il ritorno - Senza bussare ha aperto la porta',  # 'Ep.' -> gruppo 62784
    'AgADxwcAAmm_qFI': 'I segreti di Twin Peaks 3x17 Il ritorno - Il passato determina il futuro',  # 'Ep.' -> gruppo 62785
    'AgADyAcAAmm_qFI': 'I segreti di Twin Peaks 3x18 Il ritorno - Qual è il tuo nome?  FINE',  # 'Ep.' -> gruppo 62786
    'AgAD4wYAAvocgFE': "[Ep. Sub Ita] L'altra Grace - Alias Grace 1x06",  # '[Ep. Sub.' -> gruppo 69481
    'AgADqggAAly_yVE': 'Uncle Grandpa 1x01-02',  # 'S01 EP01-02' -> gruppo 72431
    'AgADuggAAly_yVE': 'Uncle Grandpa 1x03-04',  # 'S01 EP03-04' -> gruppo 72432
    'AgADxQgAAly_yVE': 'Uncle Grandpa 1x05-06',  # 'S01 EP05-06' -> gruppo 72433
    'AgADxggAAly_yVE': 'Uncle Grandpa 1x07-08',  # 'S01 EP07-08' -> gruppo 72434
    'AgADyggAAly_yVE': 'Uncle Grandpa 1x09-10',  # 'S01 EP09-10' -> gruppo 72435
    'AgAD5AgAAly_yVE': 'Uncle Grandpa 1x11-12',  # 'S01 EP11-12' -> gruppo 72436
    'AgADCAkAAly_yVE': 'Uncle Grandpa 1x13-14',  # 'S01 EP13-14' -> gruppo 72437
    'AgADnAkAAly_0VE': 'Uncle Grandpa 1x15-16',  # 'S01 EP15-16' -> gruppo 72438
    'AgADnQkAAly_0VE': 'Uncle Grandpa 1x17-18',  # 'S01 EP17-18' -> gruppo 72439
    'AgADxQsAAtNM0FE': 'Uncle Grandpa 1x19-20',  # 'S01 EP19-20' -> gruppo 72440
    'AgAD2AsAAtNM0FE': 'Uncle Grandpa 1x21-22',  # 'S01 EP21-22' -> gruppo 72441
    'AgADDwwAAtNM0FE': 'Uncle Grandpa 1x23-24',  # 'S01 EP23-24' -> gruppo 72442
    'AgADFwwAAtNM0FE': 'Uncle Grandpa 1x25-26',  # 'S01 EP25-26' -> gruppo 72443
    'AgAD3QwAAnRW2VA': 'Uncle Grandpa 1x27',  # 'S01 EP27' -> gruppo 72444
    'AgAD4QwAAnRW2VA': 'Uncle Grandpa 1x28',  # 'S01 EP28' -> gruppo 72445
    'AgAD5QwAAnRW2VA': 'Uncle Grandpa 1x29',  # 'S01 EP29' -> gruppo 72446
    'AgAD6gwAAnRW2VA': 'Uncle Grandpa 1x30',  # 'S01 EP30' -> gruppo 72447
    'AgAD6wwAAnRW2VA': 'Uncle Grandpa 1x31',  # 'S01 EP31' -> gruppo 72448
    'AgAD7wwAAnRW2VA': 'Uncle Grandpa 1x32',  # 'S01 EP32' -> gruppo 72449
    'AgAD8QwAAnRW2VA': 'Uncle Grandpa 1x33',  # 'S01 EP33' -> gruppo 72450
    'AgAD8wwAAnRW2VA': 'Uncle Grandpa 1x34',  # 'S01 EP34' -> gruppo 72451
    'AgAD-gwAAnRW2VA': 'Uncle Grandpa 1x35',  # 'S01 EP35' -> gruppo 72452
    'AgAD_gwAAnRW2VA': 'Uncle Grandpa 1x36',  # 'S01 EP36' -> gruppo 72453
    'AgADAg0AAnRW2VA': 'Uncle Grandpa 1x37',  # 'S01 EP37' -> gruppo 72454
    'AgADCg0AAnRW2VA': 'Uncle Grandpa 1x38',  # 'S01 EP38' -> gruppo 72455
    'AgADCw0AAnRW2VA': 'Uncle Grandpa 1x39',  # 'S01 EP39' -> gruppo 72456
    'AgADDA0AAnRW2VA': 'Uncle Grandpa 1x40',  # 'S01 EP40' -> gruppo 72457
    'AgADDw0AAnRW2VA': 'Uncle Grandpa 1x41-42',  # 'S01 EP41-42' -> gruppo 72458
    'AgADEA0AAnRW2VA': 'Uncle Grandpa 1x43',  # 'S01 EP43' -> gruppo 72459
    'AgADEQ0AAnRW2VA': 'Uncle Grandpa 1x44',  # 'S01 EP44' -> gruppo 72460
    'AgADEg0AAnRW2VA': 'Uncle Grandpa 1x45',  # 'S01 EP45' -> gruppo 72461
    'AgADFw0AAnRW2VA': 'Uncle Grandpa 1x46',  # 'S01 EP46' -> gruppo 72462
    'AgADGg0AAnRW2VA': 'Uncle Grandpa 1x47',  # 'S01 EP47' -> gruppo 72463
    'AgADHg0AAnRW2VA': 'Uncle Grandpa 1x48',  # 'S01 EP48' -> gruppo 72464
    'AgADHw0AAnRW2VA': 'Uncle Grandpa 1x49',  # 'S01 EP49' -> gruppo 72465
    'AgADKA0AAnRW2VA': 'Uncle Grandpa 1x50',  # 'S01 EP50' -> gruppo 72466
    'AgADLA0AAnRW2VA': 'Uncle Grandpa 1x51',  # 'S01 EP51' -> gruppo 72467
    'AgADMQ0AAnRW2VA': 'Uncle Grandpa 1x52',  # 'S01 EP52' -> gruppo 72468
    'AgADfAoAAkHK8VA': 'Uncle Grandpa 2x01',  # 'S02 EP01' -> gruppo 72470
    'AgADfQoAAkHK8VA': 'Uncle Grandpa 2x02',  # 'S02 EP02' -> gruppo 72471
    'AgADfgoAAkHK8VA': 'Uncle Grandpa 2x03',  # 'S02 EP03' -> gruppo 72472
    'AgADfwoAAkHK8VA': 'Uncle Grandpa 2x04',  # 'S02 EP04' -> gruppo 72473
    'AgADgwoAAkHK8VA': 'Uncle Grandpa 2x05',  # 'S02 EP05' -> gruppo 72474
    'AgADhwoAAkHK8VA': 'Uncle Grandpa 2x06',  # 'S02 EP06' -> gruppo 72475
    'AgADiAoAAkHK8VA': 'Uncle Grandpa 2x07',  # 'S02 EP07' -> gruppo 72476
    'AgADiQoAAkHK8VA': 'Uncle Grandpa 2x08',  # 'S02 EP08' -> gruppo 72477
    'AgADigoAAkHK8VA': 'Uncle Grandpa 2x09',  # 'S02 EP09' -> gruppo 72478
    'AgADiwoAAkHK8VA': 'Uncle Grandpa 2x10',  # 'S02 EP10' -> gruppo 72479
    'AgADshMAAlzuuVI': 'Calimero - Sigla',  # 'Sigla' -> gruppo 73401
    'AgADahQAAlzuuVI': 'Calimero - Sigla finale',  # 'Sigla finale' -> gruppo 73454
    'AgADOBQAAv9SsFI': 'Supa strikas (2008) Stagione 4 Stagione 4 Episodio 1 , 2 e 3',  # 'Stagione 4 ep.1, 2 e 3' -> gruppo 78104
    'AgADShQAAv9SsFI': 'Supa strikas (2008) Stagione 4 Stagione 4 Episodio 4 , 5 e 6',  # 'Stagione 4 ep.4, 5 e 6' -> gruppo 78105
    'AgADURQAAv9SsFI': 'Supa strikas (2008) Stagione 4 Stagione 4 Episodio 7 , 8 e 9',  # 'Stagione 4 ep.7, 8 e 9' -> gruppo 78106
    'AgAD9RAAAjho8VE': 'Scissor Seven - Ova 1',  # 'Ova 1' -> gruppo 78467
    'AgAD9hAAAjho8VE': 'Scissor Seven - Ova 2',  # 'Ova 2' -> gruppo 78468
    'AgAD-BAAAjho8VE': 'Scissor Seven - Ova 3',  # 'Ova 3' -> gruppo 78469
    'AgAD-RAAAjho8VE': 'Scissor Seven - Ova 4',  # 'Ova 4' -> gruppo 78470
    'AgADHhQAAvi1cVI': 'Scissor Seven - Ova 1',  # 'Ova 1' -> gruppo 78515
    'AgADHxQAAvi1cVI': 'Scissor Seven - Ova 2',  # 'Ova 2' -> gruppo 78516
    'AgADIBQAAvi1cVI': 'Scissor Seven - Ova 3',  # 'Ova 3' -> gruppo 78517
    'AgADIRQAAvi1cVI': 'Scissor Seven - Ova 4',  # 'Ova 4' -> gruppo 78518
    'AgADYA8AAqh22FM': "Winx Club 2x01 - La Fenice D'ombra",  # "ST 2 EP 1 - La Fenice D'ombra" -> gruppo 80231
    'AgADYg8AAqh22FM': 'Winx Club 2x02 - il ritorno delle Trix',  # 'ST 2 EP 2 - il ritorno delle Trix' -> gruppo 80232
    'AgADYw8AAqh22FM': 'Winx Club 2x03 - Missione di salvataggio',  # 'ST 2 EP 3 - Missione di salvataggio' -> gruppo 80233
    'AgADZA8AAqh22FM': 'Winx Club 2x04 - La principessa Améntia',  # 'ST 2 EP 4 - La principessa Améntia' -> gruppo 80234
    'AgADZg8AAqh22FM': 'Winx Club 2x05 - Magico Bonding',  # 'ST 2 EP 5 - Magico Bonding' -> gruppo 80235
    'AgADZQ8AAqh22FM': 'Winx Club 2x06 - il matrimonio di Brandon',  # 'ST 2 EP 6 - il matrimonio di Brandon' -> gruppo 80236
    'AgADZw8AAqh22FM': 'Winx Club 2x07 - La pietra misteriosa',  # 'ST 2 EP 7 - La pietra misteriosa' -> gruppo 80237
    'AgADaA8AAqh22FM': 'Winx Club 2x08 - il guasta feste',  # 'ST 2 EP 8 - il guasta feste' -> gruppo 80238
    'AgADaQ8AAqh22FM': 'Winx Club 2x09 - il segreto del professor Avalon',  # 'ST 2 EP 9 - il segreto del professor Avalon' -> gruppo 80239
    'AgADag8AAqh22FM': 'Winx Club 2x10 - La cripta del codice',  # 'ST 2 EP 10 - La cripta del codice' -> gruppo 80240
    'AgADnQ0AAoCp2VM': 'Winx Club 2x11 - Corsa contro il tempo',  # 'ST 2 EP 11 - Corsa contro il tempo' -> gruppo 80241
    'AgADng0AAoCp2VM': 'Winx Club 2x12 - Unite per la vittoria',  # 'ST 2 EP 12 - Unite per la vittoria' -> gruppo 80242
    'AgADoA0AAoCp2VM': 'Winx Club 2x13 - La dama del ballo',  # 'ST 2 EP 13 - La dama del ballo' -> gruppo 80243
    'AgADoQ0AAoCp2VM': 'Winx Club 2x14 - Battaglia sul pianeta Eraklyon',  # 'ST 2 EP 14 - Battaglia sul pianeta Eraklyon' -> gruppo 80244
    'AgADog0AAoCp2VM': 'Winx Club 2x15 - Lo spettacolo continua',  # 'ST 2 EP 15 - Lo spettacolo continua' -> gruppo 80245
    'AgADow0AAoCp2VM': 'Winx Club 2x16 - Hallowinx',  # 'ST 2 EP 16 - Hallowinx' -> gruppo 80246
    'AgADqQ0AAoCp2VM': 'Winx Club 2x17 - Gemellaggio con le streghe',  # 'ST 2 EP 17 - Gemellaggio con le streghe' -> gruppo 80247
    'AgADqw0AAoCp2VM': 'Winx Club 2x18 - Nel cuore di Torrenuvola',  # 'ST 2 EP 18 - Nel cuore di Torrenuvola' -> gruppo 80248
    'AgADrQ0AAoCp2VM': "Winx Club 2x19 - La spia nell'ombra",  # "ST 2 EP 19 - La spia nell'ombra" -> gruppo 80249
    'AgADsA0AAoCp2VM': 'Winx Club 2x20 - il villaggio delle Pixies',  # 'ST 2 EP 20 - il villaggio delle Pixies' -> gruppo 80250
    'AgADsg0AAoCp2VM': 'Winx Club 2x21 - il potere del Charmix',  # 'ST 2 EP 21 - il potere del Charmix' -> gruppo 80251
    'AgADtA0AAoCp2VM': 'Winx Club 2x22 - Wildland: la grande trappola',  # 'ST 2 EP 22 - Wildland: la grande trappola' -> gruppo 80252
    'AgAD6w0AAoCp2VM': 'Winx Club 2x23 - il momento della verità',  # 'ST 2 EP 23 - il momento della verità' -> gruppo 80253
    'AgAD7g0AAoCp2VM': 'Winx Club 2x24 - Prigioniera di Darkar',  # 'ST 2 EP 24 - Prigioniera di Darkar' -> gruppo 80254
    'AgAD8A0AAoCp2VM': 'Winx Club 2x25 - Faccia a faccia con il nemico',  # 'ST 2 EP 25 - Faccia a faccia con il nemico' -> gruppo 80255
    'AgAD-g0AAoCp2VM': 'Winx Club 2x26 - Le ceneri della Fenice',  # 'ST 2 EP 26 - Le ceneri della Fenice' -> gruppo 80256
    'AgADiA4AAuIxEVA': 'Winx Club 3x01 - il ballo della principessa',  # 'ST 3 EP 1 - il ballo della principessa' -> gruppo 80261
    'AgADig4AAuIxEVA': 'Winx Club 3x02 - il marchio di Valtor',  # 'ST 3 EP 2 - il marchio di Valtor' -> gruppo 80262
    'AgADiw4AAuIxEVA': 'Winx Club 3x03 - La principessa e la bestia',  # 'ST 3 EP 3 - La principessa e la bestia' -> gruppo 80263
    'AgADjA4AAuIxEVA': 'Winx Club 3x04 - Lo specchio della verità',  # 'ST 3 EP 4 - Lo specchio della verità' -> gruppo 80264
    'AgADjQ4AAuIxEVA': 'Winx Club 3x05 - il mare della paura',  # 'ST 3 EP 5 - il mare della paura' -> gruppo 80265
    'AgADjw4AAuIxEVA': 'Winx Club 3x06 - La scelta di Aisha',  # 'ST 3 EP 6 - La scelta di Aisha' -> gruppo 80266
    'AgADkQ4AAuIxEVA': 'Winx Club 3x07 - La compagnia della luce',  # 'ST 3 EP 7 - La compagnia della luce' -> gruppo 80267
    'AgADkA4AAuIxEVA': 'Winx Club 3x08 - Una sleale avversaria',  # 'ST 3 EP 8 - Una sleale avversaria' -> gruppo 80268
    'AgADkg4AAuIxEVA': 'Winx Club 3x09 - il cuore e la spada',  # 'ST 3 EP 9 - il cuore e la spada' -> gruppo 80269
    'AgADkw4AAuIxEVA': 'Winx Club 3x10 - Alfea sotto assedio',  # 'ST 3 EP 10 - Alfea sotto assedio' -> gruppo 80270
    'AgADlA4AAuIxEVA': 'Winx Club 3x11 - Trappola per fate',  # 'ST 3 EP 11 - Trappola per fate' -> gruppo 80271
    'AgADlQ4AAuIxEVA': 'Winx Club 3x12 - Le lacrime del salice nero',  # 'ST 3 EP 12 - Le lacrime del salice nero' -> gruppo 80272
    'AgADlw4AAuIxEVA': "Winx Club 3x13 - Un ultimo battito d'ali",  # "ST 3 EP 13 - Un ultimo battito d'ali" -> gruppo 80273
    'AgADmg4AAuIxEVA': 'Winx Club 3x14 - Furia!',  # 'ST 3 EP 14 - Furia!' -> gruppo 80274
    'AgADmw4AAuIxEVA': "Winx Club 3x15 - L'isola dei draghi",  # "ST 3 EP 15 - L'isola dei draghi" -> gruppo 80275
    'AgADnA4AAuIxEVA': 'Winx Club 3x16 - Dalle ceneri',  # 'ST 3 EP 16 - Dalle ceneri' -> gruppo 80276
    'AgADnQ4AAuIxEVA': 'Winx Club 3x17 - Nella tana del serpente',  # 'ST 3 EP 17 - Nella tana del serpente' -> gruppo 80277
    'AgADng4AAuIxEVA': 'Winx Club 3x18 - Lo scrigno di Valtor',  # 'ST 3 EP 18 - Lo scrigno di Valtor' -> gruppo 80278
    'AgAD6Q4AAuIxEVA': "Winx Club 3x19 - All'ultimo minuto",  # "ST 3 EP 19 - All'ultimo minuto" -> gruppo 80279
    'AgAD6w4AAuIxEVA': 'Winx Club 3x20 - La carica delle Pixie',  # 'ST 3 EP 20 - La carica delle Pixie' -> gruppo 80280
    'AgAD7Q4AAuIxEVA': 'Winx Club 3x21 - La torre rossa',  # 'ST 3 EP 21 - La torre rossa' -> gruppo 80281
    'AgAD-A4AAuIxEVA': 'Winx Club 3x22 - il labirinto di cristallo',  # 'ST 3 EP 22 - il labirinto di cristallo' -> gruppo 80282
    'AgADAw8AAuIxEVA': 'Winx Club 3x23 - La sfida dei maghi',  # 'ST 3 EP 23 - La sfida dei maghi' -> gruppo 80283
    'AgADCw8AAuIxEVA': 'Winx Club 3x24 - La rivelazione delle streghe',  # 'ST 3 EP 24 - La rivelazione delle streghe' -> gruppo 80284
    'AgADDQ8AAuIxEVA': "Winx Club 3x25 - L'ira dello Stregone",  # "ST 3 EP 25 - L'ira dello Stregone" -> gruppo 80285
    'AgADEg8AAuIxEVA': 'Winx Club 3x26 - Un nuovo inizio',  # 'ST 3 EP 26 - Un nuovo inizio' -> gruppo 80286
    'AgADGA8AAuIxEVA': 'Winx Club 4x01 - i cacciatori di fate',  # 'ST 4 EP 1 - i cacciatori di fate' -> gruppo 80290
    'AgADIA8AAuIxEVA': "Winx Club 4x02 - L'albero della vita",  # "ST 4 EP 2 - L'albero della vita" -> gruppo 80291
    'AgADIg8AAuIxEVA': "Winx Club 4x03 - L'ultima fata della terra",  # "ST 4 EP 3 - L'ultima fata della terra" -> gruppo 80292
    'AgADIw8AAuIxEVA': 'Winx Club 4x04 - Love & Pet',  # 'ST 4 EP 4 - Love & Pet' -> gruppo 80293
    'AgADJA8AAuIxEVA': 'Winx Club 4x05 - il regalo di Mitzi',  # 'ST 4 EP 5 - il regalo di Mitzi' -> gruppo 80294
    'AgADJQ8AAuIxEVA': 'Winx Club 4x06 - Una fata in pericolo',  # 'ST 4 EP 6 - Una fata in pericolo' -> gruppo 80295
    'AgADJg8AAuIxEVA': 'Winx Club 4x07 - Winx Believix',  # 'ST 4 EP 7 - Winx Believix' -> gruppo 80296
    'AgADJw8AAuIxEVA': 'Winx Club 4x08 - il cerchio bianco',  # 'ST 4 EP 8 - il cerchio bianco' -> gruppo 80297
    'AgADKA8AAuIxEVA': 'Winx Club 4x09 - Nebula',  # 'ST 4 EP 9 - Nebula' -> gruppo 80298
    'AgADKQ8AAuIxEVA': 'Winx Club 4x10 - La canzone di Musa',  # 'ST 4 EP 10 - La canzone di Musa' -> gruppo 80299
    'AgADKw8AAuIxEVA': 'Winx Club 4x11 - Winx Club per sempre!',  # 'ST 4 EP 11 - Winx Club per sempre!' -> gruppo 80300
    'AgADLQ8AAuIxEVA': 'Winx Club 4x12 - Papà! Sono una fata!',  # 'ST 4 EP 12 - Papà!' -> gruppo 80301
    'AgADLg8AAuIxEVA': "Winx Club 4x13 - L'attacco degli stregoni",  # "ST 4 EP 13 - L'attacco degli stregoni" -> gruppo 80302
    'AgADMA8AAuIxEVA': 'Winx Club 4x14 - 7: il numero perfetto',  # 'ST 4 EP 14 - 7: il numero perfetto' -> gruppo 80303
    'AgADMQ8AAuIxEVA': 'Winx Club 4x15 - Lezioni di magia',  # 'ST 4 EP 15 - Lezioni di magia' -> gruppo 80304
    'AgADMw8AAuIxEVA': 'Winx Club 4x16 - Un mondo virtuale',  # 'ST 4 EP 16 - Un mondo virtuale' -> gruppo 80305
    'AgADNA8AAuIxEVA': "Winx Club 4x17 - L'isola incantata",  # "ST 4 EP 17 - L'isola incantata" -> gruppo 80306
    'AgADNQ8AAuIxEVA': 'Winx Club 4x18 - La furia della natura',  # 'ST 4 EP 18 - La furia della natura' -> gruppo 80307
    'AgADPA8AAuIxEVA': 'Winx Club 4x19 - Nel regno di Diana',  # 'ST 4 EP 19 - Nel regno di Diana' -> gruppo 80308
    'AgADNg8AAuIxEVA': 'Winx Club 4x20 - i doni del destino',  # 'ST 4 EP 20 - i doni del destino' -> gruppo 80309
    'AgADPQ8AAuIxEVA': 'Winx Club 4x21 - La caverna di Sibylla',  # 'ST 4 EP 21 - La caverna di Sibylla' -> gruppo 80310
    'AgADPg8AAuIxEVA': 'Winx Club 4x22 - La torre gelata',  # 'ST 4 EP 22 - La torre gelata' -> gruppo 80311
    'AgADPw8AAuIxEVA': 'Winx Club 4x23 - La prova di Bloom',  # 'ST 4 EP 23 - La prova di Bloom' -> gruppo 80312
    'AgADQA8AAuIxEVA': 'Winx Club 4x24 - il giorno della giustizia',  # 'ST 4 EP 24 - il giorno della giustizia' -> gruppo 80313
    'AgADQQ8AAuIxEVA': 'Winx Club 4x25 - il segreto di Morgana',  # 'ST 4 EP 25 - il segreto di Morgana' -> gruppo 80314
    'AgADQg8AAuIxEVA': 'Winx Club 4x26 - ghiaccio e fuoco',  # 'ST 4 EP 26 - ghiaccio e fuoco' -> gruppo 80315
    'AgAD7g0AAqNyGFA': "Winx Club 5x01 - Minaccia dall'oceano",  # "ST 5 EP 1 - Minaccia dall'oceano" -> gruppo 80319
    'AgAD-A0AAqNyGFA': "Winx Club 5x03 - L'ascesa di Tritannus",  # "ST 5 EP 3 - L'ascesa di Tritannus" -> gruppo 80320
    'AgAD8A0AAqNyGFA': 'Winx Club 5x03 - Ritorno ad Alfea',  # 'ST 5 EP 3 - Ritorno ad Alfea' -> gruppo 80321
    'AgAD_A0AAqNyGFA': 'Winx Club 5x04 - il libro Sirenix',  # 'ST 5 EP 4 - il libro Sirenix' -> gruppo 80322
    'AgAD_Q0AAqNyGFA': 'Winx Club 5x05 - il magico Lilo',  # 'ST 5 EP 5 - il magico Lilo' -> gruppo 80323
    'AgAD_g0AAqNyGFA': 'Winx Club 5x06 - Potere Harmonix',  # 'ST 5 EP 6 - Potere Harmonix' -> gruppo 80324
    'AgADAQ4AAqNyGFA': 'Winx Club 5x07 - Le conchiglie luccicanti',  # 'ST 5 EP 7 - Le conchiglie luccicanti' -> gruppo 80325
    'AgADAg4AAqNyGFA': 'Winx Club 5x08 - La melodia del rubino',  # 'ST 5 EP 8 - La melodia del rubino' -> gruppo 80326
    'AgADBA4AAqNyGFA': "Winx Club 5x09 - La gemma dell'empatia",  # "ST 5 EP 9 - La gemma dell'empatia" -> gruppo 80327
    'AgADCA4AAqNyGFA': 'Winx Club 5x10 - Natale ad Alfea',  # 'ST 5 EP 10 - Natale ad Alfea' -> gruppo 80328
    'AgADCg4AAqNyGFA': 'Winx Club 5x11 - Le Trix in agguato',  # 'ST 5 EP 11 - Le Trix in agguato' -> gruppo 80329
    'AgADDw4AAqNyGFA': 'Winx Club 5x12 - Prova di coraggio',  # 'ST 5 EP 12 - Prova di coraggio' -> gruppo 80330
    'AgADFA4AAqNyGFA': 'Winx Club 5x13 - Le fate Sirenix',  # 'ST 5 EP 13 - Le fate Sirenix' -> gruppo 80331
    'AgADFw4AAqNyGFA': "Winx Club 5x14 - il trono dell'imperatore",  # "ST 5 EP 14 - il trono dell'imperatore" -> gruppo 80332
    'AgADGA4AAqNyGFA': 'Winx Club 5x15 - il pilastro della luce',  # 'ST 5 EP 15 - il pilastro della luce' -> gruppo 80333
    'AgADGQ4AAqNyGFA': "Winx Club 5x16 - L'eclisse",  # "ST 5 EP 16 - L'eclisse" -> gruppo 80334
    'AgADGg4AAqNyGFA': "Winx Club 5x17 - L'occhio che ispira le fate",  # "ST 5 EP 17 - L'occhio che ispira le fate" -> gruppo 80335
    'AgADGw4AAqNyGFA': 'Winx Club 5x18 - il divoratore',  # 'ST 5 EP 18 - il divoratore' -> gruppo 80336
    'AgADHA4AAqNyGFA': 'Winx Club 5x19 - Le balene del canto',  # 'ST 5 EP 19 - Le balene del canto' -> gruppo 80337
    'AgADHw4AAqNyGFA': 'Winx Club 5x20 - Problemi sentimentali',  # 'ST 5 EP 20 - Problemi sentimentali' -> gruppo 80338
    'AgADOw4AAqNyGFA': 'Winx Club 5x21 - Un appuntamento perfetto',  # 'ST 5 EP 21 - Un appuntamento perfetto' -> gruppo 80339
    'AgADPQ4AAqNyGFA': 'Winx Club 5x22 - Ascolta il tuo cuore',  # 'ST 5 EP 22 - Ascolta il tuo cuore' -> gruppo 80340
    'AgADPw4AAqNyGFA': 'Winx Club 5x23 - Sulle tracce di Politea',  # 'ST 5 EP 23 - Sulle tracce di Politea' -> gruppo 80341
    'AgADQg4AAqNyGFA': "Winx Club 5x24 - il respiro dell'oceano",  # "ST 5 EP 24 - il respiro dell'oceano" -> gruppo 80342
    'AgADRQ4AAqNyGFA': 'Winx Club 5x25 - Scontro epico',  # 'ST 5 EP 25 - Scontro epico' -> gruppo 80343
    'AgADSA4AAqNyGFA': "Winx Club 5x26 - La fine dell'incubo",  # "ST 5 EP 26 - La fine dell'incubo" -> gruppo 80344
    'AgAD_AwAAqNyIFA': "Winx Club 6x01 - L'ispirazione del Sirenix",  # "ST 6 EP 1 - L'ispirazione del Sirenix" -> gruppo 80348
    'AgAD_QwAAqNyIFA': 'Winx Club 6x02 - Legendarium',  # 'ST 6 EP 2 - Legendarium' -> gruppo 80349
    'AgAEDQACo3IgUA': 'Winx Club 6x03 - il collegio volante',  # 'ST 6 EP 3 - il collegio volante' -> gruppo 80350
    'AgAD9wwAAqNyKFA': 'Winx Club 6x04 - il potere Bloomix',  # 'ST 6 EP 4 - il potere Bloomix' -> gruppo 80351
    'AgAD-QwAAqNyKFA': 'Winx Club 6x05 - Golden auditorium',  # 'ST 6 EP 5 - Golden auditorium' -> gruppo 80352
    'AgADAg0AAqNyKFA': 'Winx Club 6x06 - i mangiafuoco',  # 'ST 6 EP 6 - i mangiafuoco' -> gruppo 80353
    'AgADCA0AAqNyKFA': 'Winx Club 6x07 - La biblioteca perduta',  # 'ST 6 EP 7 - La biblioteca perduta' -> gruppo 80354
    'AgADCg0AAqNyKFA': "Winx Club 6x08 - L'attacco della sfinge",  # "ST 6 EP 8 - L'attacco della sfinge" -> gruppo 80355
    'AgADCw0AAqNyKFA': 'Winx Club 6x09 - il tempio del drago verde',  # 'ST 6 EP 9 - il tempio del drago verde' -> gruppo 80356
    'AgADDw0AAqNyKFA': 'Winx Club 6x10 - La serra di Alfea',  # 'ST 6 EP 10 - La serra di Alfea' -> gruppo 80357
    'AgADEA0AAqNyKFA': 'Winx Club 6x11 - Sogni infranti',  # 'ST 6 EP 11 - Sogni infranti' -> gruppo 80358
    'AgADjw0AAi-XKFA': 'Winx Club 6x12 - i figli della notte',  # 'ST 6 EP 12 - i figli della notte' -> gruppo 80359
    'AgADFQ0AAqNyKFA': 'Winx Club 6x13 - La fata madrina',  # 'ST 6 EP 13 - La fata madrina' -> gruppo 80360
    'AgADFw0AAqNyKFA': 'Winx Club 6x14 - Mythix',  # 'ST 6 EP 14 - Mythix' -> gruppo 80361
    'AgADHA0AAqNyKFA': 'Winx Club 6x15 - il mistero di Calavera',  # 'ST 6 EP 15 - il mistero di Calavera' -> gruppo 80362
    'AgADIQ0AAqNyKFA': "Winx Club 6x16 - L'invasione degli zombie",  # "ST 6 EP 16 - L'invasione degli zombie" -> gruppo 80363
    'AgADIw0AAqNyKFA': 'Winx Club 6x17 - La maledizione di Fearwood',  # 'ST 6 EP 17 - La maledizione di Fearwood' -> gruppo 80364
    'AgADNQ0AAqNyKFA': 'Winx Club 6x18 - il totem magico',  # 'ST 6 EP 18 - il totem magico' -> gruppo 80365
    'AgADSg0AAqNyKFA': 'Winx Club 6x19 - Regina per un giorno',  # 'ST 6 EP 19 - Regina per un giorno' -> gruppo 80366
    'AgADTQ0AAqNyKFA': 'Winx Club 6x20 - il banchetto di Solaria',  # 'ST 6 EP 20 - il banchetto di Solaria' -> gruppo 80367
    'AgADTg0AAqNyKFA': 'Winx Club 6x21 - Un amore mostruoso',  # 'ST 6 EP 21 - Un amore mostruoso' -> gruppo 80368
    'AgADUA0AAqNyKFA': 'Winx Club 6x22 - Music Cafè',  # 'ST 6 EP 22 - Music Cafè' -> gruppo 80369
    'AgADUQ0AAqNyKFA': "Winx Club 6x23 - L'inno di Alfea",  # "ST 6 EP 23 - L'inno di Alfea" -> gruppo 80370
    'AgADVA0AAqNyKFA': 'Winx Club 6x24 - Scontro fra campioni',  # 'ST 6 EP 24 - Scontro fra campioni' -> gruppo 80371
    'AgADVQ0AAqNyKFA': 'Winx Club 6x25 - Acheron',  # 'ST 6 EP 25 - Acheron' -> gruppo 80372
    'AgADXQ0AAqNyKFA': 'Winx Club 6x26 - Winx per sempre',  # 'ST 6 EP 26 - Winx per sempre' -> gruppo 80373
    'AgADLAwAAreT2FE': 'Winx Club 7x01 - il parco naturale di Alfea',  # 'ST 7 EP 1 - il parco naturale di Alfea' -> gruppo 80375
    'AgADLQwAAreT2FE': 'Winx Club 7x02 - Giovani fate crescono',  # 'ST 7 EP 2 - Giovani fate crescono' -> gruppo 80376
    'AgADLgwAAreT2FE': 'Winx Club 7x03 - Butterflix',  # 'ST 7 EP 3 - Butterflix' -> gruppo 80377
    'AgADLwwAAreT2FE': "Winx Club 7x04 - il primo colore dell'universo",  # "ST 7 EP 4 - il primo colore dell'universo" -> gruppo 80378
    'AgADMAwAAreT2FE': 'Winx Club 7x05 - Un amico dal passato',  # 'ST 7 EP 5 - Un amico dal passato' -> gruppo 80379
    'AgADMQwAAreT2FE': 'Winx Club 7x06 - Avventura su Lynphea',  # 'ST 7 EP 6 - Avventura su Lynphea' -> gruppo 80380
    'AgADMgwAAreT2FE': 'Winx Club 7x07 - Attenti al magilupo',  # 'ST 7 EP 7 - Attenti al magilupo' -> gruppo 80381
    'AgADMwwAAreT2FE': 'Winx Club 7x08 - Ritorno al medioevo',  # 'ST 7 EP 8 - Ritorno al medioevo' -> gruppo 80382
    'AgADNQwAAreT2FE': 'Winx Club 7x09 - il gatto fatato',  # 'ST 7 EP 9 - il gatto fatato' -> gruppo 80383
    'AgADNgwAAreT2FE': 'Winx Club 7x10 - Winx in trappola',  # 'ST 7 EP 10 - Winx in trappola' -> gruppo 80384
    'AgADNwwAAreT2FE': 'Winx Club 7x11 - Missione nella Giungla',  # 'ST 7 EP 11 - Missione nella Giungla' -> gruppo 80385
    'AgADOAwAAreT2FE': "Winx Club 7x12 - L'animale fatato di Tecna",  # "ST 7 EP 12 - L'animale fatato di Tecna" -> gruppo 80386
    'AgADOgwAAreT2FE': "Winx Club 7x13 - il segreto dell'unicorno",  # "ST 7 EP 13 - il segreto dell'unicorno" -> gruppo 80387
    'AgADOwwAAreT2FE': 'Winx Club 7x14 - potere Tynix',  # 'ST 7 EP 14 - potere Tynix' -> gruppo 80388
    'AgADPAwAAreT2FE': 'Winx Club 7x15 - Le pietre magiche',  # 'ST 7 EP 15 - Le pietre magiche' -> gruppo 80389
    'AgADPgwAAreT2FE': 'Winx Club 7x16 - Ritorno a Baia Paradiso',  # 'ST 7 EP 16 - Ritorno a Baia Paradiso' -> gruppo 80390
    'AgADPwwAAreT2FE': 'Winx Club 7x17 - Viaggio in una goccia',  # 'ST 7 EP 17 - Viaggio in una goccia' -> gruppo 80391
    'AgADQAwAAreT2FE': 'Winx Club 7x18 - il rapimento di Stella',  # 'ST 7 EP 18 - il rapimento di Stella' -> gruppo 80392
    'AgADQgwAAreT2FE': "Winx Club 7x19 - L'arcobaleno di Magix",  # "ST 7 EP 19 - L'arcobaleno di Magix" -> gruppo 80393
    'AgADRgwAAreT2FE': 'Winx Club 7x20 - Baby Winx',  # 'ST 7 EP 20 - Baby Winx' -> gruppo 80394
    'AgADSgwAAreT2FE': 'Winx Club 7x21 - Pazzo, pazzo mondo',  # 'ST 7 EP 21 - Pazzo, pazzo mondo' -> gruppo 80395
    'AgADTgwAAreT2FE': 'Winx Club 7x22 - il regno dei diamanti',  # 'ST 7 EP 22 - il regno dei diamanti' -> gruppo 80396
    'AgADTwwAAreT2FE': 'Winx Club 7x23 - il cuore di Alfea',  # 'ST 7 EP 23 - il cuore di Alfea' -> gruppo 80397
    'AgADUQwAAreT2FE': 'Winx Club 7x24 - La farfalla dorata',  # 'ST 7 EP 24 - La farfalla dorata' -> gruppo 80398
    'AgADUwwAAreT2FE': 'Winx Club 7x25 - Un patto inatteso',  # 'ST 7 EP 25 - Un patto inatteso' -> gruppo 80399
    'AgADVAwAAreT2FE': 'Winx Club 7x26 - il potere degli animali fatati',  # 'ST 7 EP 26 - il potere degli animali fatati' -> gruppo 80400
    'AgADYRMAAqKdCFI': 'Winx Club 8x01 - La notte delle stelle',  # 'ST 8 EP 1 - La notte delle stelle' -> gruppo 80402
    'AgADbxMAAqKdCFI': 'Winx Club 8x02 - il regno delle Lumen',  # 'ST 8 EP 2 - il regno delle Lumen' -> gruppo 80403
    'AgADiBMAAqKdCFI': 'Winx Club 8x03 - Attacco al nucleo',  # 'ST 8 EP 3 - Attacco al nucleo' -> gruppo 80404
    'AgADoBMAAqKdCFI': 'Winx Club 8x04 - Popstar!',  # 'ST 8 EP 4 - Popstar!' -> gruppo 80405
    'AgADrRMAAqKdCFI': 'Winx Club 8x05 - il segreto di Orion',  # 'ST 8 EP 5 - il segreto di Orion' -> gruppo 80406
    'AgADxhMAAqKdCFI': 'Winx Club 8x06 - La stella faro',  # 'ST 8 EP 6 - La stella faro' -> gruppo 80407
    'AgAD3xMAAqKdCFI': 'Winx Club 8x07 - Trappola su Prometia',  # 'ST 8 EP 7 - Trappola su Prometia' -> gruppo 80408
    'AgAD7xMAAqKdCFI': 'Winx Club 8x08 - Negli abissi di Andros',  # 'ST 8 EP 8 - Negli abissi di Andros' -> gruppo 80409
    'AgADBRQAAqKdCFI': 'Winx Club 8x09 - La luce di Gorgol',  # 'ST 8 EP 9 - La luce di Gorgol' -> gruppo 80410
    'AgADLRQAAqKdCFI': "Winx Club 8x10 - il potere dell'idra",  # "ST 8 EP 10 - il potere dell'idra" -> gruppo 80411
    'AgADOhQAAqKdCFI': 'Winx Club 8x11 - il tesoro magico di Syderia',  # 'ST 8 EP 11 - il tesoro magico di Syderia' -> gruppo 80412
    'AgADUxQAAqKdCFI': 'Winx Club 8x12 - Festa a sorpresa',  # 'ST 8 EP 12 - Festa a sorpresa' -> gruppo 80413
    'AgADaRQAAqKdCFI': "Winx Club 8x13 - L'ombra di Valtor",  # "ST 8 EP 13 - L'ombra di Valtor" -> gruppo 80414
    'AgADtAwAAu6HCFI': 'Winx Club 8x14 - La stella dei desideri',  # 'ST 8 EP 14 - La stella dei desideri' -> gruppo 80415
    'AgADtQwAAu6HCFI': 'Winx Club 8x15 - Una nuova missione',  # 'ST 8 EP 15 - Una nuova missione' -> gruppo 80416
    'AgADvgwAAu6HCFI': 'Winx Club 8x16 - La festa dello sparx',  # 'ST 8 EP 16 - La festa dello sparx' -> gruppo 80417
    'AgADqwwAAu6HEFI': 'Winx Club 8x17 - il vestito della regina',  # 'ST 8 EP 17 - il vestito della regina' -> gruppo 80418
    'AgADrgwAAu6HEFI': 'Winx Club 8x18 - La valle degli unicorni alati',  # 'ST 8 EP 18 - La valle degli unicorni alati' -> gruppo 80419
    'AgADsQwAAu6HEFI': 'Winx Club 8x19 - La torre oltre le nuvole',  # 'ST 8 EP 19 - La torre oltre le nuvole' -> gruppo 80420
    'AgADtAwAAu6HEFI': 'Winx Club 8x20 - il cuore verde di Lynphea',  # 'ST 8 EP 20 - il cuore verde di Lynphea' -> gruppo 80421
    'AgADuQwAAu6HEFI': 'Winx Club 8x21 - La gara di ballo di Melody',  # 'ST 8 EP 21 - La gara di ballo di Melody' -> gruppo 80422
    'AgADuwwAAu6HEFI': "Winx Club 8x22 - il segreto dell'armonia",  # "ST 8 EP 22 - il segreto dell'armonia" -> gruppo 80423
    'AgADvwwAAu6HEFI': 'Winx Club 8x23 - Fra terra e mare',  # 'ST 8 EP 23 - Fra terra e mare' -> gruppo 80424
    'AgADwwwAAu6HEFI': 'Winx Club 8x24 - Tra i ghiacci di Dyamond',  # 'ST 8 EP 24 - Tra i ghiacci di Dyamond' -> gruppo 80425
    'AgADxQwAAu6HEFI': 'Winx Club 8x25 - La volpe bianca',  # 'ST 8 EP 25 - La volpe bianca' -> gruppo 80426
    'AgADxwwAAu6HEFI': 'Winx Club 8x26 - Scritto nelle stelle',  # 'ST 8 EP 26 - Scritto nelle stelle' -> gruppo 80427
    'AgADchcAAr-IgVM': 'Starblazers - Sigla iniziale',  # 'Sigla iniziale' -> gruppo 81349
    'AgADnBcAAr-IgVM': 'Starblazers 2 - Sigla iniziale',  # 'Sigla iniziale' -> gruppo 81377
    'AgADbBQAAgXheVM': 'Robottino - Sigla iniziale',  # 'Sigla iniziale' -> gruppo 81491
    'AgADOBMAAoIIeFM': 'Super Kid - Sigla iniziale',  # 'Sigla iniziale' -> gruppo 81535
    'AgADZwcAAsrPcVM': "L'Uomo Tigre - Sigla",  # 'Sigla' -> gruppo 81697
    'AgADCAgAAkGTMFM': 'No Game No Life - Film',  # 'Film' -> gruppo 83828
    'AgAD2AMAAmesSFA': 'No Game No Life - Oav 1',  # 'Oav 1' -> gruppo 83829
    'AgAD2QMAAmesSFA': 'No Game No Life - Oav 2',  # 'Oav 2' -> gruppo 83830
    'AgAD2gMAAmesSFA': 'No Game No Life - Oav 3',  # 'Oav 3' -> gruppo 83831
    'AgAD2wMAAmesSFA': 'No Game No Life - Oav 4',  # 'Oav 4' -> gruppo 83832
    'AgAD3AMAAmesSFA': 'No Game No Life - Oav 5',  # 'Oav 5' -> gruppo 83833
    'AgAD3QMAAmesSFA': 'No Game No Life - Oav 6',  # 'Oav 6' -> gruppo 83834
    'AgAD6RQAAuQKyVI': 'Dalla mia Finestra – Al di là del Mare (2023)',  # '' -> gruppo 91104
    'AgADRhsAAhQtGVA': 'Time Bokan - Le Macchine del Tempo - Oav 1',  # 'Oav 1' -> gruppo 92521
    'AgADWRsAAhQtGVA': 'Time Bokan - Le Macchine del Tempo - Oav 2',  # 'Oav 2' -> gruppo 92522
    'AgADywMAAsSNiVM': 'Date a Live - Oav',  # 'Oav' -> gruppo 92815
    'AgAD7QMAAsSNiVM': 'Date a Live - Ova',  # 'Ova' -> gruppo 92827
    'AgADEQkAAlXs6FI': 'Date a Live - Spin Off - Parte 1',  # 'Parte 1' -> gruppo 92842
    'AgADEgkAAlXs6FI': 'Date a Live - Spin Off - Parte 2',  # 'Parte 2' -> gruppo 92843
}

def nome_cartella_serie(serie: str, stagione: int) -> str:
    if stagione:
        return f"{serie} — Stagione {stagione}"
    return serie


def id_serie(serie: str, stagione: int) -> str:
    """Id breve e stabile per i pulsanti (callback max 64 byte)."""
    import hashlib
    chiave = f"{normalizza(serie)}|{stagione}"
    return hashlib.sha1(chiave.encode()).hexdigest()[:12]


class Archivio:
    """Archivio JSON (stato.json): video, ultimi testi e offset.

    Scelto al posto di SQLite perché su GitHub Actions lo stato va
    ricommittato nella repo a fine sessione: un JSON è testo, si committa
    e si legge facilmente. Cresce piano (file_id + frasi, niente video).
    Le righe sono dict con le stesse chiavi di prima.
    """

    def __init__(self, percorso: str | Path = ":memory:"):
        self.percorso = None if str(percorso) == ":memory:" else Path(percorso)
        self.video: list[dict] = []
        self.ultimi_testi: dict[str, dict] = {}
        # Titolo corrente per serie di episodi (chat+topic+mittente):
        # dopo la scheda, 1x02/1x03 ereditano il titolo anche se il
        # messaggio precedente è il video dell'episodio prima.
        self.titoli_correnti: dict[str, dict] = {}
        # Cartelle = topic del gruppo forum: nome per chat+thread,
        # registro id->nome per i pulsanti, e cartella corrente
        # dell'import privato (marcatore #cartella) per chat+mittente.
        self.nomi_topic: dict[str, str] = {}
        self.cartelle_nomi: dict[str, str] = {}
        self.cartelle_import: dict[str, dict] = {}
        # Episodi visti per utente: user_id -> [video_id, ...]
        self.visti: dict[str, list[int]] = {}
        # Preferiti da guardare dopo, per utente: user_id -> [video_id]
        self.preferiti: dict[str, list[int]] = {}
        self.meta: dict[str, str] = {}
        self._prossimo_id = 1
        self._sporco = False
        # Indici in memoria (mai salvati): con ~90.000 video le scansioni
        # lineari a ogni ricerca/pulsante rendevano il bot lento.
        self._per_id: dict[int, dict] = {}
        self._per_unique: dict[str, dict] = {}
        self._norm: dict[int, tuple[str, frozenset]] = {}
        self._analisi: dict[int, tuple | None] = {}
        self._serie_norm: dict[int, str] = {}
        self._gruppi_cache: list[dict] | None = None
        self._cartelle_cache: list[tuple[str, int]] | None = None
        # Cartella riclassificata dei vecchi record senza topic,
        # calcolata una volta per record (46k storici).
        self._storico_cache: dict[int, str] = {}
        # Titoli originali dei record corretti in memoria (id -> titolo
        # salvato in stato.json), per non riscrivere lo stato.
        self._titoli_originali: dict[int, str] = {}
        if self.percorso and self.percorso.exists():
            dati = json.loads(self.percorso.read_text(encoding="utf-8"))
            self.video = dati.get("video", [])
            self.ultimi_testi = dati.get("ultimi_testi", {})
            self.titoli_correnti = dati.get("titoli_correnti", {})
            self.nomi_topic = dati.get("nomi_topic", {})
            self.cartelle_nomi = dati.get("cartelle_nomi", {})
            self.cartelle_import = dati.get("cartelle_import", {})
            self.visti = dati.get("visti", {})
            self.preferiti = dati.get("preferiti", {})
            self.meta = dati.get("meta", {})
            self._prossimo_id = dati.get("prossimo_id", len(self.video) + 1)
            self._ripulisci_descrizioni_intere()
        self._applica_correzioni_titoli()
        for riga in self.video:
            self._indicizza(riga)

    def _applica_correzioni_titoli(self) -> None:
        """Titolo vero ai 575 record storici dubbi, solo in memoria.

        Vedi _CORREZIONI_TITOLI_STORICO: lo stato.json conserva il
        titolo originale, salva() lo rimette prima di scrivere.
        """
        for riga in self.video:
            corretto = _CORREZIONI_TITOLI_STORICO.get(
                riga.get("file_unique_id") or "")
            if corretto and riga.get("prima_frase") != corretto:
                self._titoli_originali[riga["id"]] = (
                    riga.get("prima_frase") or "")
                riga["prima_frase"] = corretto

    def _indicizza(self, riga) -> None:
        self._per_id[riga["id"]] = riga
        if riga.get("file_unique_id"):
            self._per_unique[riga["file_unique_id"]] = riga
        frase_norm = normalizza(riga.get("prima_frase", ""))
        self._norm[riga["id"]] = (frase_norm, frozenset(frase_norm.split()))
        self._analisi.pop(riga["id"], None)
        self._serie_norm.pop(riga["id"], None)
        self._storico_cache.pop(riga["id"], None)

    def _invalida_cache(self) -> None:
        self._gruppi_cache = None
        self._cartelle_cache = None

    def _ripulisci_descrizioni_intere(self) -> None:
        """Toglie trama/descrizione completa da uno stato salvato prima.

        In archivio resta solo la prima frase (il titolo). Se una riga
        vecchia ha solo la descrizione intera, la prima frase viene
        ricavata da lì prima di cancellarla. Anche gli ultimi testi
        ricordati vengono ridotti alla prima frase.
        """
        for riga in self.video:
            if not riga.get("prima_frase") and riga.get("descrizione"):
                riga["prima_frase"] = prima_frase(riga["descrizione"])
                self._sporco = True
            for campo in ("descrizione", "descrizione_norm"):
                if campo in riga:
                    del riga[campo]
                    self._sporco = True
        for ultimo in self.ultimi_testi.values():
            testo = ultimo.get("testo", "")
            frase = prima_frase(testo)
            if frase != testo:
                ultimo["testo"] = frase
                self._sporco = True
        for corrente in self.titoli_correnti.values():
            titolo = corrente.get("titolo", "")
            frase = prima_frase(titolo)
            if frase != titolo:
                corrente["titolo"] = frase
                self._sporco = True

    def salva(self) -> None:
        """Scrive stato.json in modo atomico, solo se qualcosa è cambiato.

        I titoli corretti in memoria (_CORREZIONI_TITOLI_STORICO)
        tornano originali nello stato scritto: la correzione resta
        reversibile e stato.json non viene riscritto coi nuovi titoli.
        """
        if not self.percorso or not self._sporco:
            return
        corretti = {}
        for riga in self.video:
            if riga["id"] in self._titoli_originali:
                corretti[riga["id"]] = riga.get("prima_frase") or ""
                riga["prima_frase"] = self._titoli_originali[riga["id"]]
        try:
            self._salva_su_disco()
        finally:
            for riga in self.video:
                if riga["id"] in corretti:
                    riga["prima_frase"] = corretti[riga["id"]]

    def _salva_su_disco(self) -> None:
        dati = {
            "video": self.video,
            "ultimi_testi": self.ultimi_testi,
            "titoli_correnti": self.titoli_correnti,
            "nomi_topic": self.nomi_topic,
            "cartelle_nomi": self.cartelle_nomi,
            "cartelle_import": self.cartelle_import,
            "visti": self.visti,
            "preferiti": self.preferiti,
            "meta": self.meta,
            "prossimo_id": self._prossimo_id,
        }
        temporaneo = self.percorso.with_suffix(self.percorso.suffix + ".tmp")
        temporaneo.write_text(
            json.dumps(dati, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")
        temporaneo.replace(self.percorso)
        self._sporco = False

    def _segna(self) -> None:
        self._sporco = True

    # -- cartelle (topic) -------------------------------------------------
    @staticmethod
    def _categoria_pulita(categoria) -> str:
        nome = re.sub(r"\s+", " ", (categoria or "")).strip()[:80]
        return nome or SENZA_CARTELLA

    def _categoria_registrata(self, riga) -> str:
        """Cartella salvata nel record (topic vero o Senza cartella).

        È quella da usare per decidere se un reinoltro può aggiornarla:
        la riclassificazione degli storici è solo di visualizzazione.
        """
        categoria = self._categoria_pulita(riga.get("categoria"))
        if categoria.startswith("Topic "):
            # Nome provvisorio: se nel frattempo il nome vero è arrivato
            # (messaggio di servizio forum), mostra quello. Il thread
            # può stare nella categoria stessa ("Topic 167135") anche
            # quando gruppo_id/thread_id del record sono quelli
            # dell'import privato.
            vero = self.nomi_topic.get(
                f"{riga.get('gruppo_id')}:{riga.get('thread_id')}")
            if not vero:
                match = re.fullmatch(r"Topic (\d+)", categoria)
                if match:
                    for chiave, nome in self.nomi_topic.items():
                        if chiave.endswith(f":{match.group(1)}"):
                            vero = nome
                            break
            if vero:
                return vero
        return categoria

    def categoria_video(self, riga) -> str:
        """Cartella mostrata: topic vero, o riclassificazione storico.

        Solo i record senza cartella (vecchio Archivio storico)
        vengono riclassificati al volo; chi ha un topic vero resta
        dov'è, cartelle dedicate comprese.
        """
        categoria = self._categoria_registrata(riga)
        if categoria != SENZA_CARTELLA:
            return categoria
        cartella = self._storico_cache.get(riga["id"])
        if cartella is None:
            cartella = cartella_storico(riga)
            self._storico_cache[riga["id"]] = cartella
        return cartella

    def registra_nome_topic(self, chat_id, thread_id, nome) -> None:
        nome = self._categoria_pulita(nome)
        if thread_id is None or nome == SENZA_CARTELLA:
            return
        chiave = f"{chat_id}:{thread_id}"
        self._cartelle_cache = None
        if self.nomi_topic.get(chiave) != nome:
            self.nomi_topic[chiave] = nome
            self._segna()
        # Aggiorna i video già indicizzati in quel topic col nome
        # provvisorio "Topic <id>".
        for riga in self.video:
            if (((riga.get("gruppo_id") == chat_id
                    and riga.get("thread_id") == thread_id)
                    or riga.get("categoria") == f"Topic {thread_id}")
                    and riga.get("categoria") != nome):
                riga["categoria"] = nome
                self._segna()

    def nome_topic(self, chat_id, thread_id) -> str:
        if thread_id is None:
            return SENZA_CARTELLA
        return self.nomi_topic.get(f"{chat_id}:{thread_id}",
                                   f"Topic {thread_id}")

    def ricorda_cartella_import(self, chat_id, mittente_id, categoria, data):
        self.cartelle_import[f"{chat_id}:{mittente_id}"] = {
            "categoria": self._categoria_pulita(categoria), "data": data,
        }
        self._segna()

    def cartella_import(self, chat_id, mittente_id) -> str:
        voce = self.cartelle_import.get(f"{chat_id}:{mittente_id}") or {}
        return self._categoria_pulita(voce.get("categoria"))

    def id_cartella(self, nome: str) -> int:
        """Id stabile per i pulsanti (i nomi possono essere lunghi)."""
        nome = self._categoria_pulita(nome)
        if nome == SENZA_CARTELLA:
            return 0
        for chiave, valore in self.cartelle_nomi.items():
            if valore == nome:
                return int(chiave)
        nuovo = max([int(k) for k in self.cartelle_nomi] or [0]) + 1
        self.cartelle_nomi[str(nuovo)] = nome
        self._segna()
        return nuovo

    def nome_cartella_da_id(self, cartella_id: int) -> str:
        if cartella_id == 0:
            return SENZA_CARTELLA
        return self.cartelle_nomi.get(str(cartella_id), "")

    def cartelle(self) -> list[tuple[str, int]]:
        """(nome, quanti video) per cartella, più piene prima."""
        if self._cartelle_cache is not None:
            return self._cartelle_cache
        conteggi: dict[str, int] = {}
        for riga in self.video:
            nome = self.categoria_video(riga)
            if nome in CARTELLE_NASCOSTE:
                continue
            conteggi[nome] = conteggi.get(nome, 0) + 1
        self._cartelle_cache = sorted(
            conteggi.items(), key=lambda x: (-x[1], normalizza(x[0])))
        return self._cartelle_cache

    def per_cartella(self, nome: str, limite: int = 10) -> list[dict]:
        righe = [r for r in self.video if self.categoria_video(r) == nome]
        return sorted(righe, key=lambda r: (r["data"], r["id"]),
                      reverse=True)[:limite]

    def gruppi_serie(self, righe=None, minimo=3) -> list[dict]:
        """Cartelle serie/stagione: episodi raggruppati dai titoli.

        Solo gruppi con almeno `minimo` episodi (una serie vera, non
        un film col numero nel titolo). Episodi ordinati per numero.
        """
        if righe is None and minimo == 3 and self._gruppi_cache is not None:
            return self._gruppi_cache
        gruppi: dict[tuple, dict] = {}
        for riga in (self.video if righe is None else righe):
            if riga["id"] in self._analisi:
                analisi = self._analisi[riga["id"]]
            else:
                analisi = analizza_episodio(riga.get("prima_frase", ""))
                self._analisi[riga["id"]] = analisi
            if not analisi:
                continue
            serie, stagione, numero, etichetta = analisi
            self._serie_norm[riga["id"]] = normalizza(serie)
            canonico = nome_serie_canonico(serie, stagione)
            if not canonico:
                continue
            serie, stagione = canonico
            chiave = (normalizza(serie), stagione)
            gruppo = gruppi.setdefault(chiave, {
                "serie": serie, "stagione": stagione,
                "nome": nome_cartella_serie(serie, stagione),
                "id": id_serie(serie, stagione), "episodi": [],
            })
            gruppo["episodi"].append((numero, etichetta, riga))
        risultato = []
        for gruppo in gruppi.values():
            if len(gruppo["episodi"]) < minimo:
                # Pattern episodio esplicito (NxNN/SxxExx/Ep N): è una
                # puntata anche da sola, cartella comunque.
                esplicito = all(
                    re.search(r"(?i)(\b\d{1,2}\s*[x×]\s*\d{1,3}\b"
                              r"|\bs\d{1,2}\s*e\d{1,3}\b"
                              r"|\b(?:episodio|ep\.?|puntata)[\s\-–—]*\d{1,3}\b"
                              r"|-ep-\s*\d)",
                              r.get("prima_frase", ""))
                    for _, _, r in gruppo["episodi"])
                if not esplicito:
                    continue
            # Gruppi da solo numero finale ("LA SIGNORA IN ROSA 42"):
            # veri solo se tanti e con numerazione plausibile, così i
            # sequel dei film (Sharknado 2, 3...) non diventano serie.
            numeri = [n for n, _, _ in gruppo["episodi"]]
            solo_finale = all(
                re.search(r"\s\d{1,3}$", r.get("prima_frase", ""))
                and not re.search(
                    r"(?i)\b(episodio|ep\.?|puntata|stagione|season)\b",
                    r.get("prima_frase", ""))
                and not re.search(r"(?i)(episodio|ep\.?|puntata|lesson|lezione)\s+\d+$",
                                  r.get("prima_frase", ""))
                and not re.search(r"\d+\.\s", r.get("prima_frase", ""))
                and not re.search(r"\d\s*[x×]\s*\d", r.get("prima_frase", ""))
                for _, _, r in gruppo["episodi"])
            if solo_finale and not (
                    len(numeri) >= 5 and (max(numeri) <= len(numeri) + 5
                    or len(numeri) >= 20)):
                continue
            gruppo["episodi"].sort(key=lambda e: (e[0], e[2]["data"], e[2]["id"]))
            # Doppioni: lo stesso episodio caricato più volte nel gruppo
            # (file diversi, stessa etichetta) si mostra una volta sola,
            # preferendo la copia con copertina. Es. Alta infedeltà:
            # 220 copie per 50 episodi veri.
            unici: dict[tuple, tuple] = {}
            ordine: list[tuple] = []
            for episodio in gruppo["episodi"]:
                chiave_ep = (episodio[0], normalizza(episodio[1]))
                if chiave_ep not in unici:
                    unici[chiave_ep] = episodio
                    ordine.append(chiave_ep)
                elif (episodio[2].get("locandina")
                        and not unici[chiave_ep][2].get("locandina")):
                    unici[chiave_ep] = episodio
            gruppo["episodi"] = [unici[c] for c in ordine]
            risultato.append(gruppo)
        risultato.sort(key=lambda g: (normalizza(g["serie"]), g["stagione"]))
        if righe is None and minimo == 3:
            self._gruppi_cache = risultato
        return risultato

    def gruppo_serie_da_id(self, serie_id: str):
        for gruppo in self.gruppi_serie():
            if gruppo["id"] == serie_id:
                return gruppo
        return None

    def gruppo_di(self, riga):
        """Gruppo serie/stagione a cui appartiene il video, se c'è."""
        analisi = analizza_episodio(riga.get("prima_frase", ""))
        if not analisi:
            return None
        canonico = nome_serie_canonico(analisi[0], analisi[1])
        if not canonico:
            return None
        serie, stagione = canonico
        chiave_id = id_serie(serie, stagione)
        for gruppo in self.gruppi_serie():
            if gruppo["id"] == chiave_id:
                return {**gruppo, "serie": serie, "stagione": stagione,
                        "nome": nome_cartella_serie(serie, stagione)}
        return None

    # -- episodi visti ----------------------------------------------------
    def segna_visto(self, utente_id, video_id: int, visto=True) -> None:
        if utente_id is None:
            return
        elenco = self.visti.setdefault(str(utente_id), [])
        if visto and video_id not in elenco:
            elenco.append(video_id)
            self._segna()
        elif not visto and video_id in elenco:
            elenco.remove(video_id)
            self._segna()

    # -- preferiti ---------------------------------------------------------
    def nei_preferiti(self, utente_id, video_id: int) -> bool:
        return video_id in self.preferiti.get(str(utente_id), [])

    def imposta_preferito(self, utente_id, video_id: int) -> bool:
        """Aggiunge/rimuove dai preferiti; ritorna True se ora c'è."""
        elenco = self.preferiti.setdefault(str(utente_id), [])
        if video_id in elenco:
            elenco.remove(video_id)
            self._segna()
            return False
        elenco.append(video_id)
        self._segna()
        return True

    def preferiti_di(self, utente_id) -> list[dict]:
        righe = [self.per_id(i) for i in
                 reversed(self.preferiti.get(str(utente_id), []))]
        return [r for r in righe if r]

    def ha_visto(self, utente_id, video_id: int) -> bool:
        return video_id in self.visti.get(str(utente_id), [])

    def quanti_visti(self, utente_id, gruppo: dict) -> int:
        visti = set(self.visti.get(str(utente_id), []))
        return sum(1 for _, _, r in gruppo["episodi"] if r["id"] in visti)

    def serie_in_corso(self, utente_id) -> list[dict]:
        """Serie/stagioni iniziate e non finite, col prossimo episodio."""
        risultato = []
        for gruppo in self.gruppi_serie():
            visti = self.quanti_visti(utente_id, gruppo)
            if 0 < visti < len(gruppo["episodi"]):
                prossimo = next(
                    (e for e in gruppo["episodi"]
                     if not self.ha_visto(utente_id, e[2]["id"])), None)
                risultato.append({**gruppo, "visti": visti,
                                  "prossimo": prossimo})
        return risultato

    def prossimo_episodio(self, riga):
        """Episodio successivo nella stessa serie (anche stagione dopo)."""
        analisi = analizza_episodio(riga.get("prima_frase", ""))
        if not analisi:
            return None
        serie, stagione, numero, _ = analisi
        self.gruppi_serie()  # riempie la cache delle analisi
        candidati = []
        for altra in self.video:
            if altra["id"] == riga["id"]:
                continue
            a = self._analisi.get(altra["id"])
            if a and self._serie_norm.get(altra["id"]) == normalizza(serie):
                candidati.append((a[1], a[2], altra))
        candidati.sort(key=lambda x: (x[0], x[1]))
        for st, num, altra in candidati:
            if (st, num) > (stagione, numero):
                return altra
        return None

    def salva_video(self, *, file_id, file_unique_id, descrizione, gruppo_id,
                    message_id, media_group_id, data,
                    frase_pronta=False, categoria=None,
                    thread_id=None, locandina=None, trama=None, info=None) -> tuple[int, bool]:
        """Ritorna (id, nuovo). Deduplica per file_unique_id.

        Se il video era già presente senza prima frase e ora ne ha una,
        viene completata; idem per la cartella se era sconosciuta.
        Della descrizione si salva solo la prima frase.
        """
        # frase_pronta: descrizione già ridotta a prima frase (es.
        # "<titolo> 1x01"), non va ri-tagliata alla punteggiatura.
        frase = descrizione.strip()[:300] if frase_pronta else prima_frase(descrizione)
        categoria = self._categoria_pulita(categoria)
        riga = self._per_unique.get(file_unique_id)
        if riga is not None:
            if True:
                esistente = riga.get("prima_frase") or ""
                # Aggiorna anche un titolo povero ("1.", "1x01" senza
                # serie) quando il reinoltro porta quello completo.
                # Coda numerica del titolo vecchio ("23 e 24",
                # "9. Vergogna"): se il reinoltro con scheda porta
                # la stessa coda con la serie giusta davanti, vince
                # anche se il vecchio titolo aveva una serie sbagliata.
                coda = re.search(
                    r"(\d{1,3}\.\s+[A-Za-zÀ-ÿ].*"
                    r"|\d{1,3}(?:\s+e\s+\d{1,3})?)$", esistente)
                analisi_vecchia = analizza_episodio(esistente)
                analisi_nuova = analizza_episodio(frase)
                stessa_puntata = (
                    analisi_vecchia and analisi_nuova
                    and analisi_vecchia[1:3] == analisi_nuova[1:3]
                    and normalizza(analisi_vecchia[0])
                    != normalizza(analisi_nuova[0]))
                povero = (not esistente
                          or re.fullmatch(r"\d{1,3}\.?", esistente)
                          or etichetta_episodio(esistente)
                          or stessa_puntata
                          or (len(frase) > len(esistente)
                              and (normalizza(esistente)
                                   in normalizza(frase)
                                   or (coda and normalizza(coda.group(1))
                                       in normalizza(frase)))))
                if frase and povero and frase != esistente:
                    riga["prima_frase"] = frase
                    self._indicizza(riga)
                    self._invalida_cache()
                    self._segna()
                # Sovrascrive: una scheda giusta reinoltrata deve poter
                # correggere copertina/trama attaccate per errore.
                if locandina and riga.get("locandina") != locandina:
                    riga["locandina"] = locandina
                    self._segna()
                if trama and riga.get("trama") != trama:
                    riga["trama"] = trama
                    self._segna()
                if info and riga.get("info") != info:
                    riga["info"] = info
                    self._segna()
                attuale = self._categoria_registrata(riga)
                if categoria != SENZA_CARTELLA and (
                        attuale == SENZA_CARTELLA
                        or attuale.startswith("Topic ")):
                    riga["categoria"] = categoria
                    if thread_id is not None:
                        riga["thread_id"] = thread_id
                    self._cartelle_cache = None
                    self._segna()
                return riga["id"], False
        riga = {
            "id": self._prossimo_id,
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "prima_frase": frase,
            "categoria": categoria,
            "thread_id": thread_id,
            "gruppo_id": gruppo_id,
            "message_id": message_id,
            "media_group_id": media_group_id,
            "data": data,
            "locandina": locandina,
            "trama": trama or "",
            "info": info or "",
        }
        self._prossimo_id += 1
        self.video.append(riga)
        self._indicizza(riga)
        self._invalida_cache()
        self._segna()
        return riga["id"], True

    def aggancia_scheda(self, titolo, locandina=None, trama=None, info=None) -> int:
        """Attacca locandina/trama ai video il cui titolo inizia così.

        Serve al recupero copertine: si reinoltrano solo le schede foto
        e il bot le aggancia ai film/episodi già in archivio.
        """
        chiave = normalizza(titolo_scheda(titolo))
        if not chiave or (not locandina and not trama):
            return 0
        agganciati = 0
        for riga in self.video:
            frase = self._norm.get(riga["id"], ("",))[0]
            if frase == chiave or frase.startswith(chiave + " "):
                if locandina and riga.get("locandina") != locandina:
                    riga["locandina"] = locandina
                    agganciati += 1
                    self._segna()
                if trama and riga.get("trama") != trama:
                    riga["trama"] = trama
                    self._segna()
                if info and riga.get("info") != info:
                    riga["info"] = info
                    self._segna()
        return agganciati

    def completa_album(self, gruppo_id, media_group_id, descrizione,
                       frase_pronta=False, categoria=None) -> None:
        """Applica prima frase (e cartella) agli altri video dell'album."""
        if not media_group_id or not descrizione:
            return
        for riga in self.video:
            if (riga["gruppo_id"] == gruppo_id
                    and riga["media_group_id"] == media_group_id):
                if not riga.get("prima_frase"):
                    riga["prima_frase"] = (
                        descrizione.strip()[:300] if frase_pronta
                        else prima_frase(descrizione))
                    self._indicizza(riga)
                    self._invalida_cache()
                    self._segna()
                if categoria and self._categoria_registrata(riga) == SENZA_CARTELLA:
                    riga["categoria"] = self._categoria_pulita(categoria)
                    self._cartelle_cache = None
                    self._segna()

    def descrizione_album(self, gruppo_id, media_group_id) -> str:
        if not media_group_id:
            return ""
        for riga in self.video:
            if (riga["gruppo_id"] == gruppo_id
                    and riga["media_group_id"] == media_group_id
                    and riga.get("prima_frase")):
                return riga["prima_frase"]
        return ""

    @staticmethod
    def _chiave_testo(chat_id, thread_id=None) -> str:
        # Nei forum ogni topic ha la sua descrizione precedente: senza
        # separazione, la caption di un film in un topic potrebbe essere
        # agganciata a un video arrivato in un altro topic.
        if thread_id is None:
            return str(chat_id)
        return f"{chat_id}:{thread_id}"

    def ricorda_testo(self, chat_id, testo, mittente_id, message_id, data,
                      thread_id=None, locandina=None) -> None:
        # Titolo + locandina + trama breve della scheda, per la scheda film.
        self.ultimi_testi[self._chiave_testo(chat_id, thread_id)] = {
            "chat_id": chat_id, "thread_id": thread_id,
            "testo": titolo_scheda(testo),
            "locandina": locandina, "trama": estrai_trama(testo),
            "info": estrai_info_scheda(testo),
            "mittente_id": mittente_id, "message_id": message_id, "data": data,
            "usata": False,
        }
        self._segna()

    def ultimo_testo(self, chat_id, thread_id=None):
        return self.ultimi_testi.get(self._chiave_testo(chat_id, thread_id))

    def segna_scheda_usata(self, chat_id, thread_id=None) -> None:
        scheda = self.ultimo_testo(chat_id, thread_id)
        if scheda is not None and not scheda.get("usata"):
            scheda["usata"] = True
            self._segna()

    def completa_senza_titolo(self, chat_id, thread_id, scheda) -> int:
        """Titolo a un video senza nome indicizzato prima della modifica
        della scheda: solo se il candidato è unico, stesso topic, subito
        dopo la scheda (message_id e entro un'ora)."""
        candidati = [
            r for r in self.video
            if r.get("gruppo_id") == chat_id
            and r.get("thread_id") == thread_id
            and not (r.get("prima_frase") or "").strip()
            and (r.get("message_id") or 0) > (scheda.get("message_id") or 0)
            and 0 <= (r.get("data") or 0) - (scheda.get("data_originale")
                     or scheda.get("data") or 0) <= 3600
        ]
        if len(candidati) != 1 or not scheda.get("testo"):
            return 0
        riga = candidati[0]
        riga["prima_frase"] = scheda["testo"]
        if scheda.get("locandina"):
            riga["locandina"] = scheda["locandina"]
        if scheda.get("trama"):
            riga["trama"] = scheda["trama"]
        if scheda.get("info"):
            riga["info"] = scheda["info"]
        self._indicizza(riga)
        self._invalida_cache()
        self._segna()
        return 1

    @staticmethod
    def _chiave_titolo(chat_id, thread_id, mittente_id) -> str:
        return f"{chat_id}:{thread_id}:{mittente_id}"

    def ricorda_titolo_corrente(self, chat_id, thread_id, mittente_id,
                                titolo, data) -> None:
        titolo = titolo_scheda(titolo)
        if not titolo:
            return
        self.titoli_correnti[self._chiave_titolo(chat_id, thread_id, mittente_id)] = {
            "chat_id": chat_id, "thread_id": thread_id,
            "mittente_id": mittente_id, "titolo": titolo, "data": data,
        }
        self._segna()

    def titolo_corrente(self, chat_id, thread_id, mittente_id):
        return self.titoli_correnti.get(
            self._chiave_titolo(chat_id, thread_id, mittente_id))

    def cerca(self, query: str, limite: int = 10,
              categoria: str | None = None) -> list[dict]:
        parole = normalizza(query).split()
        if not parole:
            return []
        risultati = []
        query_norm = " ".join(parole)
        for riga in self.video:
            if categoria and self.categoria_video(riga) != categoria:
                continue
            # Si cerca solo nella prima frase salvata (il titolo):
            # la trama non è in archivio e non è cercabile.
            frase_norm, parole_frase = self._norm.get(
                riga["id"], ("", frozenset()))
            if not frase_norm:
                continue
            # Ogni parola cercata deve stare all'inizio di una parola del
            # titolo: "gto" non deve trovare "Remington".
            if not all(any(pf.startswith(p) for pf in parole_frase)
                       for p in parole):
                continue
            punteggio = 0
            if query_norm in frase_norm:
                punteggio += 100
            punteggio += sum(10 for p in parole if p in parole_frase)
            risultati.append((punteggio, riga["data"], riga["id"], riga))
        risultati.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        return [r for *_, r in risultati[:limite]]

    def ultimi(self, limite: int = 10) -> list[dict]:
        return sorted(self.video, key=lambda r: (r["data"], r["id"]),
                      reverse=True)[:limite]

    def per_id(self, video_id: int):
        return self._per_id.get(video_id)

    def quanti(self) -> int:
        return len(self.video)

    def get_meta(self, chiave: str, default: str = "") -> str:
        return self.meta.get(chiave, default)

    def set_meta(self, chiave: str, valore: str) -> None:
        if self.meta.get(chiave) != valore:
            self.meta[chiave] = valore
            self._segna()


def tg_chiamata(token: str, metodo: str, parametri: dict | None = None) -> dict:
    dati = json.dumps(parametri or {}).encode("utf-8")
    # Un reset di connessione non deve far perdere la risposta: riprova
    # fino a 3 volte sugli errori di rete (non sugli errori API Telegram).
    ultimo_errore = None
    for tentativo in range(3):
        richiesta = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{metodo}",
            data=dati,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(richiesta, timeout=70) as risposta:
                corpo = json.loads(risposta.read().decode("utf-8"))
            break
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError) as errore:
            ultimo_errore = errore
            if tentativo < 2:
                time.sleep(2 * (tentativo + 1))
    else:
        raise ultimo_errore
    if not corpo.get("ok"):
        raise RuntimeError(f"Telegram {metodo}: {corpo.get('description', corpo)}")
    return corpo.get("result")


class Bot:
    def __init__(self, archivio: Archivio, invia, *, gruppi_consentiti=None,
                 utenti_consentiti=None, finestra_secondi=600,
                 richiedi_stesso_mittente=True, scadenza_titolo_secondi=3600):
        """invia(metodo, parametri) -> risultato Bot API (mockabile nei test)."""
        self.archivio = archivio
        self.invia = invia
        self.gruppi_consentiti = gruppi_consentiti or set()
        self.utenti_consentiti = utenti_consentiti or set()
        self.finestra_secondi = finestra_secondi
        self.richiedi_stesso_mittente = richiedi_stesso_mittente
        # Quanto a lungo il titolo della serie resta valido per gli
        # episodi successivi (rinnovato a ogni episodio indicizzato).
        self.scadenza_titolo_secondi = scadenza_titolo_secondi

    # -- permessi ---------------------------------------------------------
    def _gruppo_ok(self, chat_id: int) -> bool:
        return not self.gruppi_consentiti or chat_id in self.gruppi_consentiti

    def _utente_ok(self, user_id) -> bool:
        return not self.utenti_consentiti or user_id in self.utenti_consentiti

    # -- invio ------------------------------------------------------------
    def _messaggio(self, chat_id, testo, pulsanti=None):
        parametri = {"chat_id": chat_id, "text": testo}
        if pulsanti:
            parametri["reply_markup"] = {"inline_keyboard": pulsanti}
        return self.invia("sendMessage", parametri)

    def _pulsante_preferito(self, riga, utente_id):
        dentro = (utente_id is not None
                  and self.archivio.nei_preferiti(utente_id, riga["id"]))
        return {"text": ("⭐ Nei preferiti — tocca per rimuovere" if dentro
                         else "⭐ Aggiungi ai preferiti"),
                "callback_data": f"pref:{riga['id']}"}

    def _pulsante_indietro(self, riga=None, origine=None):
        # Da un film si torna alla cartella da cui è stato aperto,
        # alla stessa pagina; senza origine, alla sua cartella o menu.
        if origine:
            cartella_id, pagina = origine
            if cartella_id == 0:
                # Vecchio pulsante verso l'Archivio storico, che non
                # esiste più: torna all'elenco cartelle.
                return {"text": "⬅️ Indietro (Cartelle)",
                        "callback_data": "menu:cartelle"}
            nome = self.archivio.nome_cartella_da_id(cartella_id)
            return {"text": f"⬅️ Indietro ({nome})"[:60],
                    "callback_data": f"cartella:{cartella_id}:{pagina}"}
        if riga is not None:
            # Episodio: Indietro torna alla sua cartella serie/stagione,
            # anche se aperto senza origine (es. Archivio storico).
            gruppo = self.archivio.gruppo_di(riga)
            if gruppo:
                return {"text": f"⬅️ Indietro ({gruppo['nome']})"[:60],
                        "callback_data": f"serie:{gruppo['id']}"}
            categoria = self.archivio.categoria_video(riga)
            if categoria != SENZA_CARTELLA:
                return {"text": f"⬅️ Indietro ({categoria})"[:60],
                        "callback_data":
                        f"cartella:{self.archivio.id_cartella(categoria)}"}
        return {"text": "⬅️ Indietro", "callback_data": "menu:home"}

    def _manda_video(self, chat_id, riga, utente_id=None, origine=None):
        caption = riga["prima_frase"] or "Video senza descrizione"
        categoria = self.archivio.categoria_video(riga)
        if categoria != SENZA_CARTELLA:
            caption += f"\n📁 {categoria}"
        parametri = {
            "chat_id": chat_id,
            "video": riga["file_id"],
            "caption": caption,
        }
        pulsanti = []
        if utente_id is not None and analizza_episodio(riga.get("prima_frase", "")):
            # Aprirlo = vederlo: segna visto, con pulsante per correggere.
            self.archivio.segna_visto(utente_id, riga["id"], True)
            pulsanti.append([{
                "text": "✅ Visto — tocca per segnare non visto",
                "callback_data": f"nonvisto:{riga['id']}",
            }])
            prossimo = self.archivio.prossimo_episodio(riga)
            if prossimo:
                pulsanti.append([{
                    "text": "⏭️ Prossimo episodio",
                    "callback_data": f"video:{prossimo['id']}",
                }])
        pulsanti.append([self._pulsante_preferito(riga, utente_id)])
        if riga.get("locandina") or riga.get("trama"):
            suffisso = f":{origine[0]}:{origine[1]}" if origine else ""
            pulsanti.append([{
                "text": "ℹ️ Scheda film",
                "callback_data": f"scheda:{riga['id']}{suffisso}",
            }])
        pulsanti.append([self._pulsante_indietro(riga, origine)])
        parametri["reply_markup"] = {"inline_keyboard": pulsanti}
        return self.invia("sendVideo", parametri)

    def _manda_scheda(self, chat_id, riga, utente_id=None, origine=None):
        titolo = riga.get("prima_frase") or "Senza titolo"
        categoria = self.archivio.categoria_video(riga)
        testo = f"🎬 {titolo}"
        if categoria != SENZA_CARTELLA:
            testo += f"\n📁 {categoria}"
        if riga.get("info"):
            testo += f"\nℹ️ {riga['info']}"
        if riga.get("trama"):
            testo += f"\n\n{riga['trama']}"
        suffisso = f":{origine[0]}:{origine[1]}" if origine else ""
        pulsanti = [[{"text": "▶️ Guarda",
                      "callback_data": f"video:{riga['id']}{suffisso}"}],
                    [self._pulsante_preferito(riga, utente_id)],
                    [self._pulsante_indietro(riga, origine)]]
        if riga.get("locandina"):
            return self.invia("sendPhoto", {
                "chat_id": chat_id, "photo": riga["locandina"],
                "caption": testo[:1024],
                "reply_markup": {"inline_keyboard": pulsanti},
            })
        return self._messaggio(chat_id, testo, pulsanti)

    def _manda_menu(self, chat_id):
        pulsanti = [
            [{"text": "🔍 Cerca un film", "callback_data": "menu:cerca"},
             {"text": "📁 Cartelle", "callback_data": "menu:cartelle"}],
            [{"text": "📺 Serie TV", "callback_data": "menu:serie"},
             {"text": "▶️ Continua", "callback_data": "menu:continua"}],
            [{"text": "🆕 Ultimi aggiunti", "callback_data": "menu:ultimi"},
             {"text": "⭐ Preferiti", "callback_data": "menu:preferiti"}],
        ]
        self._messaggio(
            chat_id,
            "🎬 Benvenuto! Cosa vuoi guardare?\n"
            "Puoi anche scrivere direttamente il titolo da cercare.",
            pulsanti)

    def _lista(self, chat_id, righe, titolo, mostra_cartella=False):
        pulsanti = []
        righe_testo = [titolo]
        for i, riga in enumerate(righe, 1):
            etichetta = f"{i}. {riga['prima_frase'] or 'Senza descrizione'}"[:60]
            pulsanti.append([{"text": etichetta, "callback_data": f"video:{riga['id']}"}])
            if mostra_cartella:
                righe_testo.append(
                    f"{i}. {riga['prima_frase'] or 'Senza descrizione'}"
                    f" — 📁 {self.archivio.categoria_video(riga)}")
        self._messaggio(chat_id, "\n".join(righe_testo), pulsanti)

    def _lista_raggruppata(self, chat_id, righe, titolo, limite=10,
                          indietro=None, pagina=0, prefisso_pagina=None):
        """Ultimi titoli: gli episodi di una serie in un'unica cartella.

        Con prefisso_pagina (es. "cartella:3") sfoglia il catalogo a
        pagine da `limite`, con tasti Avanti/Indietro pagina.
        """
        gruppi = self.archivio.gruppi_serie()
        per_video = {r["id"]: g for g in gruppi for _, _, r in g["episodi"]}
        voci, visti_gruppi, titoli_visti = [], set(), set()
        for riga in righe:
            chiave = normalizza(riga.get("prima_frase", ""))
            if chiave and chiave in titoli_visti:
                continue
            titoli_visti.add(chiave)
            gruppo = per_video.get(riga["id"])
            if gruppo:
                if gruppo["id"] in visti_gruppi:
                    continue
                visti_gruppi.add(gruppo["id"])
                voci.append([{
                    "text": f"📁 {gruppo['nome']} ({len(gruppo['episodi'])} episodi)"[:60],
                    "callback_data": f"serie:{gruppo['id']}",
                }])
            else:
                voci.append([{
                    "text": f"{riga['prima_frase'] or 'Senza descrizione'}"[:60],
                    "callback_data": f"video:{riga['id']}",
                }])
        pagine = max(1, -(-len(voci) // limite))
        pagina = min(max(pagina, 0), pagine - 1)
        pulsanti = [list(riga) for riga in
                    voci[pagina * limite:(pagina + 1) * limite]]
        if prefisso_pagina and prefisso_pagina.startswith("cartella:"):
            # Aprendo un film da questa pagina, Indietro torna qui.
            cartella_id = prefisso_pagina.split(":", 1)[1]
            for riga in pulsanti:
                for pulsante in riga:
                    if pulsante["callback_data"].startswith("video:"):
                        pulsante["callback_data"] += (
                            f":{cartella_id}:{pagina}")
        if prefisso_pagina and pagine > 1:
            navigazione = []
            if pagina > 0:
                navigazione.append({
                    "text": "◀️ Indietro",
                    "callback_data": f"{prefisso_pagina}:{pagina - 1}"})
            navigazione.append({
                "text": f"Pagina {pagina + 1}/{pagine}",
                "callback_data": f"{prefisso_pagina}:{pagina}"})
            if pagina < pagine - 1:
                navigazione.append({
                    "text": "Avanti ▶️",
                    "callback_data": f"{prefisso_pagina}:{pagina + 1}"})
            pulsanti.append(navigazione)
        if indietro:
            pulsanti.append([{"text": "⬅️ Indietro",
                              "callback_data": indietro}])
        self._messaggio(chat_id, titolo, pulsanti)

    @staticmethod
    def _nome_cartella_mostrato(nome: str) -> str:
        return nome

    def _mostra_cartelle(self, chat_id):
        cartelle = self.archivio.cartelle()
        if not cartelle:
            self._messaggio(chat_id, "Archivio vuoto: nessuna cartella finora.")
            return
        pulsanti = [[{
            "text": f"📁 {self._nome_cartella_mostrato(nome)} ({quanti})"[:60],
            "callback_data": f"cartella:{self.archivio.id_cartella(nome)}",
        }] for nome, quanti in cartelle]
        self._messaggio(chat_id, "Le tue cartelle: tocca una per vedere "
                                 "gli ultimi titoli.", pulsanti)

    # -- ricerca ----------------------------------------------------------
    def cerca_e_rispondi(self, chat_id, query, utente_id=None):
        query = (query or "").strip()
        if not query:
            self._messaggio(chat_id, "Scrivi cosa cercare, es. /cerca gatto sul tetto")
            return
        # Filtro cartella facoltativo: "/cerca Film natalizi: grinch"
        categoria = None
        if ":" in query:
            prefisso, _, resto = query.partition(":")
            for nome, _ in self.archivio.cartelle():
                if normalizza(nome) == normalizza(prefisso) and resto.strip():
                    categoria, query = nome, resto.strip()
                    break
        risultati = self.archivio.cerca(query, limite=500, categoria=categoria)
        dove = f" nella cartella «{categoria}»" if categoria else ""
        if not risultati:
            self._messaggio(
                chat_id,
                f"Nessun video trovato per «{query}»{dove}. "
                "Prova con altre parole della descrizione.",
            )
            return
        # Episodi della stessa serie/stagione: una cartella sola,
        # dentro ci sono tutti gli episodi in ordine.
        gruppi = self.archivio.gruppi_serie(risultati)
        in_gruppo = {r["id"] for g in gruppi for _, _, r in g["episodi"]}
        singoli, titoli_visti = [], set()
        for r in risultati:
            chiave = normalizza(r.get("prima_frase", ""))
            if r["id"] in in_gruppo or chiave in titoli_visti:
                continue
            titoli_visti.add(chiave)
            singoli.append(r)
            if len(singoli) >= 10:
                break
        if not gruppi and len(singoli) == 1:
            self._manda_video(chat_id, singoli[0], utente_id)
            return
        pulsanti = [[{
            "text": self._testo_cartella_serie(g, utente_id)[:60],
            "callback_data": f"serie:{g['id']}",
        }] for g in gruppi[:20]]
        for i, riga in enumerate(singoli, 1):
            cartella = self.archivio.categoria_video(riga)
            suffisso = (f" — 📁 {cartella}"
                        if categoria is None and cartella != SENZA_CARTELLA
                        else "")
            pulsanti.append([{
                "text": f"{i}. {riga['prima_frase'] or 'Senza descrizione'}{suffisso}"[:60],
                "callback_data": f"video:{riga['id']}",
            }])
        testo = f"Ho trovato {len(risultati)} video per «{query}»{dove}."
        if gruppi:
            testo += "\nLe serie sono raggruppate per stagione: tocca la cartella per gli episodi."
        self._messaggio(chat_id, testo, pulsanti)

    def _testo_cartella_serie(self, gruppo, utente_id=None) -> str:
        testo = f"📁 {gruppo['nome']} ({len(gruppo['episodi'])} episodi"
        if utente_id is not None:
            visti = self.archivio.quanti_visti(utente_id, gruppo)
            if visti:
                testo += f", visti {visti}"
        return testo + ")"

    def _mostra_continua(self, chat_id, utente_id):
        in_corso = self.archivio.serie_in_corso(utente_id)
        if not in_corso:
            self._messaggio(
                chat_id,
                "Nessuna serie in corso. Cerca una serie e apri un "
                "episodio: da lì ricordo io dove sei arrivato.")
            return
        pulsanti = []
        for gruppo in in_corso[:20]:
            _, etichetta, riga = gruppo["prossimo"]
            pulsanti.append([{
                "text": (f"▶️ {gruppo['serie']} "
                         + (f"S{gruppo['stagione']} · " if gruppo["stagione"] else "")
                         + f"{etichetta} "
                         f"({gruppo['visti']}/{len(gruppo['episodi'])})")[:60],
                "callback_data": f"video:{riga['id']}",
            }])
        self._messaggio(chat_id, "Continua da dove eri rimasto:", pulsanti)

    def _mostra_preferiti(self, chat_id, utente_id):
        righe = self.archivio.preferiti_di(utente_id)
        if not righe:
            self._messaggio(
                chat_id,
                "Nessun preferito ancora. Apri un film e tocca "
                "«⭐ Aggiungi ai preferiti» per guardarlo dopo.",
                [[{"text": "⬅️ Indietro", "callback_data": "menu:home"}]])
            return
        pulsanti = [[{
            "text": f"⭐ {riga['prima_frase'] or 'Senza descrizione'}"[:60],
            "callback_data": f"video:{riga['id']}",
        }] for riga in righe[:30]]
        pulsanti.append([{"text": "⬅️ Indietro",
                          "callback_data": "menu:home"}])
        self._messaggio(chat_id,
                        f"⭐ I tuoi preferiti ({len(righe)}), da guardare dopo:",
                        pulsanti)

    def _mostra_serie(self, chat_id, utente_id=None):
        gruppi = self.archivio.gruppi_serie()
        if not gruppi:
            self._messaggio(chat_id, "Nessuna serie con episodi in archivio finora.")
            return
        gruppi = sorted(gruppi, key=lambda g: -len(g["episodi"]))[:30]
        pulsanti = [[{
            "text": self._testo_cartella_serie(g, utente_id)[:60],
            "callback_data": f"serie:{g['id']}",
        }] for g in gruppi]
        self._messaggio(
            chat_id,
            "Le serie più grandi in archivio. Per una serie precisa "
            "cercala per nome, es. /cerca chuck",
            pulsanti)

    # -- indicizzazione ---------------------------------------------------
    @staticmethod
    def _mittente(messaggio):
        mittente = messaggio.get("from") or {}
        if mittente.get("id"):
            return mittente["id"]
        chat_mittente = messaggio.get("sender_chat") or {}
        return chat_mittente.get("id")

    @staticmethod
    def _file_video(messaggio):
        """Ritorna (file_id, file_unique_id) per video e documenti video.

        Le animazioni (GIF) sono escluse di proposito.
        """
        video = messaggio.get("video")
        if video:
            return video["file_id"], video["file_unique_id"]
        documento = messaggio.get("document")
        if documento:
            mime = documento.get("mime_type") or ""
            nome = (documento.get("file_name") or "").lower()
            if mime.startswith("video/") or Path(nome).suffix in ESTENSIONI_VIDEO:
                return documento["file_id"], documento["file_unique_id"]
        return None

    def _precedente_valido(self, messaggio, chat_id) -> str:
        """Prima frase del messaggio precedente, se vale come descrizione."""
        precedente = self.archivio.ultimo_testo(
            chat_id, messaggio.get("message_thread_id"))
        if not precedente:
            return ""
        if not self._scheda_valida(precedente, messaggio):
            return ""
        return precedente["testo"]

    def _scheda_valida(self, scheda, messaggio) -> bool:
        """Scheda agganciabile al video: entro la finestra normale, o
        entro 30 minuti se è una scheda foto non ancora usata dello
        stesso mittente (caso reale 28/12/2026: scheda alle 10:52,
        video alle 11:05, titolo perso). Oltre, o se già usata da un
        altro video, niente: si attaccherebbe il titolo sbagliato."""
        if not scheda or scheda.get("data") is None:
            return False
        scarto = (messaggio.get("date") or 0) - scheda["data"]
        if not (0 <= scarto <= max(self.finestra_secondi, 1800)):
            return False
        mittente = self._mittente(messaggio)
        stesso = (mittente is not None
                  and scheda.get("mittente_id") is not None
                  and mittente == scheda["mittente_id"])
        if scarto <= self.finestra_secondi:
            if self.richiedi_stesso_mittente and not stesso \
                    and mittente is not None \
                    and scheda.get("mittente_id") is not None:
                return False
            return True
        return bool(scheda.get("locandina") and not scheda.get("usata")
                    and stesso)

    def _chiave_mittente_titolo(self, messaggio):
        # Con stesso-mittente richiesto il titolo è per mittente; senza,
        # vale per chiunque posti episodi in quella chat/topic.
        return self._mittente(messaggio) if self.richiedi_stesso_mittente else None

    def _titolo_corrente_valido(self, messaggio, chat_id) -> str:
        corrente = self.archivio.titolo_corrente(
            chat_id, messaggio.get("message_thread_id"),
            self._chiave_mittente_titolo(messaggio))
        if not corrente:
            return ""
        data_video = messaggio.get("date") or 0
        if not (0 <= data_video - corrente["data"] <= self.scadenza_titolo_secondi):
            return ""
        return corrente["titolo"]

    def _aggiorna_titolo_corrente(self, messaggio, chat_id, titolo):
        if titolo:
            self.archivio.ricorda_titolo_corrente(
                chat_id, messaggio.get("message_thread_id"),
                self._chiave_mittente_titolo(messaggio), titolo,
                messaggio.get("date") or int(time.time()))

    def _frase_per(self, messaggio, chat_id) -> str:
        """Prima frase da associare al video (solo quella va in archivio).

        Caption vera -> vince. Caption-episodio ("1x01") -> titolo della
        scheda precedente o titolo corrente della serie + etichetta.
        Senza caption -> scheda/messaggio precedente, poi album.
        """
        caption = (messaggio.get("caption") or "").strip()
        episodio = etichetta_episodio(caption) or episodio_con_titolo(caption)
        if episodio:
            # Vince la base più recente tra scheda precedente e titolo
            # corrente (una caption vera arrivata dopo la scheda aggiorna
            # il titolo corrente e deve prevalere sulla scheda vecchia).
            precedente = self._precedente_valido(messaggio, chat_id)
            if titolo_generico(precedente):
                precedente = ""
            corrente = self._titolo_corrente_valido(messaggio, chat_id)
            if titolo_generico(corrente):
                corrente = ""
            base = corrente
            if precedente and not etichetta_episodio(precedente):
                ultimo = self.archivio.ultimo_testo(
                    chat_id, messaggio.get("message_thread_id"))
                titolo = self.archivio.titolo_corrente(
                    chat_id, messaggio.get("message_thread_id"),
                    self._chiave_mittente_titolo(messaggio))
                if not corrente or (ultimo and titolo
                                    and ultimo["data"] >= titolo["data"]):
                    base = precedente
            if base:
                # Rinnova la scadenza: il prossimo episodio eredita ancora.
                self._aggiorna_titolo_corrente(messaggio, chat_id, base)
                return f"{base} {episodio}"[:300]
            return episodio
        if caption:
            frase = prima_frase(caption)
            # "Re dei Mech 5" poi "Episodi 6, 7...": il titolo corrente
            # è la serie senza il numero, così il pacchetto eredita bene.
            analisi = analizza_episodio(frase)
            if analisi:
                corrente = analisi[0] + (
                    f" Stagione {analisi[1]}" if analisi[1] else "")
            else:
                corrente = frase
            self._aggiorna_titolo_corrente(messaggio, chat_id, corrente)
            return frase
        precedente = self._precedente_valido(messaggio, chat_id)
        if precedente:
            self._aggiorna_titolo_corrente(messaggio, chat_id, precedente)
            return precedente
        return self.archivio.descrizione_album(
            chat_id, messaggio.get("media_group_id"))

    def _descrizione_per(self, messaggio, chat_id):
        return self._frase_per(messaggio, chat_id)

    def _categoria_per(self, messaggio, chat_id, tipo_chat) -> str:
        """Cartella del video: topic nel gruppo, marcatore in privato."""
        if tipo_chat in ("group", "supergroup"):
            return self.archivio.nome_topic(
                chat_id, messaggio.get("message_thread_id"))
        return self.archivio.cartella_import(
            chat_id, self._mittente(messaggio))

    def _indicizza(self, messaggio, chat_id, tipo_chat="supergroup"):
        """Indicizza il video; ritorna la prima frase salvata (o None)."""
        file_video = self._file_video(messaggio)
        if not file_video:
            return None
        frase = self._frase_per(messaggio, chat_id)
        categoria = self._categoria_per(messaggio, chat_id, tipo_chat)
        scheda = self.archivio.ultimo_testo(
            chat_id, messaggio.get("message_thread_id")) or {}
        if not self._scheda_valida(scheda, messaggio):
            scheda = {}
        # Locandina/trama solo se la scheda è di QUESTO film: un video
        # con caption propria arrivato dopo la scheda di un altro film
        # non deve ereditarne copertina e trama.
        if scheda and frase and not scheda_compatibile(
                frase, scheda.get("testo", "")):
            scheda = {}
        self.archivio.salva_video(
            file_id=file_video[0],
            file_unique_id=file_video[1],
            descrizione=frase,
            frase_pronta=True,
            gruppo_id=chat_id,
            message_id=messaggio.get("message_id"),
            media_group_id=messaggio.get("media_group_id"),
            data=messaggio.get("date") or int(time.time()),
            categoria=categoria,
            thread_id=messaggio.get("message_thread_id"),
            locandina=scheda.get("locandina"),
            trama=scheda.get("trama"),
            info=scheda.get("info"),
        )
        if scheda and not messaggio.get("caption"):
            # Scheda consumata da questo video: un secondo video senza
            # caption oltre la finestra non deve ereditare lo stesso titolo.
            self.archivio.segna_scheda_usata(
                chat_id, messaggio.get("message_thread_id"))
        # Se la caption è arrivata su un elemento dell'album, completa gli altri.
        if messaggio.get("caption"):
            self.archivio.completa_album(
                chat_id, messaggio.get("media_group_id"), frase,
                frase_pronta=True, categoria=categoria)
        return frase

    def _ricorda_precedente(self, messaggio, chat_id, mittente, testo):
        """Ricorda testo/caption come possibile descrizione del prossimo video.

        Vale anche per foto e altri media non-video: nel gruppo Film la
        scheda del film è una foto con caption lunga, seguita dal video
        senza caption.
        """
        if testo:
            foto = messaggio.get("photo") or []
            locandina = foto[-1].get("file_id") if foto else None
            self.archivio.ricorda_testo(
                chat_id, testo, mittente, messaggio.get("message_id"),
                messaggio.get("date") or int(time.time()),
                thread_id=messaggio.get("message_thread_id"),
                locandina=locandina)
            if locandina:
                # Recupero copertine / scheda di un film già in archivio.
                self.archivio.aggancia_scheda(
                    testo, locandina, estrai_trama(testo),
                    estrai_info_scheda(testo))
            # Nuova scheda/descrizione: diventa il titolo corrente della
            # serie (sostituisce quello precedente) per gli episodi.
            if not etichetta_episodio(testo) and not titolo_generico(testo):
                chiave = mittente if self.richiedi_stesso_mittente else None
                self.archivio.ricorda_titolo_corrente(
                    chat_id, messaggio.get("message_thread_id"), chiave,
                    testo, messaggio.get("date") or int(time.time()))

    def _gestisci_modifica_gruppo(self, messaggio, chat_id, mittente):
        """Scheda/caption modificata nel gruppo, in silenzio.

        La scheda modificata diventa la descrizione precedente (con la
        data della modifica) e, se un video senza titolo è arrivato
        subito dopo la scheda originale, lo completa.
        """
        caption = (messaggio.get("caption") or "").strip()
        testo = (messaggio.get("text") or "").strip()
        contenuto = caption or testo
        if not contenuto or contenuto.startswith("/"):
            return
        thread_id = messaggio.get("message_thread_id")
        originale = dict(messaggio)
        originale["date"] = messaggio.get("date") or int(time.time())
        self._ricorda_precedente(originale, chat_id, mittente, contenuto)
        scheda = self.archivio.ultimo_testo(chat_id, thread_id) or {}
        scheda = dict(scheda)
        scheda["data_originale"] = messaggio.get("date") or scheda.get("data")
        if self.archivio.completa_senza_titolo(chat_id, thread_id, scheda):
            self.archivio.segna_scheda_usata(chat_id, thread_id)
        # La finestra riparte dalla modifica per i video successivi.
        scheda_corrente = self.archivio.ultimo_testo(chat_id, thread_id)
        if scheda_corrente is not None and messaggio.get("edit_date"):
            scheda_corrente["data"] = messaggio["edit_date"]
            self.archivio._segna()

    # -- update -----------------------------------------------------------
    def gestisci_update(self, update: dict):
        callback = update.get("callback_query")
        if callback:
            self._gestisci_callback(callback)
            return
        messaggio = update.get("message")
        modificato = False
        if not messaggio:
            # Caption aggiunta/modificata dopo (caso reale: scheda foto
            # senza caption, video subito dopo, titolo aggiunto con una
            # modifica): senza questo il video resta "Senza descrizione".
            messaggio = update.get("edited_message")
            modificato = messaggio is not None
        if not messaggio:
            return
        chat = messaggio.get("chat") or {}
        chat_id = chat.get("id")
        tipo = chat.get("type")
        mittente = self._mittente(messaggio)
        testo = (messaggio.get("text") or "").strip()

        if tipo in ("group", "supergroup"):
            # Invisibile nel gruppo: indicizza in silenzio, non risponde
            # mai (niente benvenuto, niente reazioni a comandi o testo).
            if not self._gruppo_ok(chat_id):
                return
            # Nome del topic dai messaggi di servizio del forum: così
            # la cartella si chiama "Serie tv" e non "Topic 123".
            for campo in ("forum_topic_created", "forum_topic_edited"):
                servizio = messaggio.get(campo) or {}
                if servizio.get("name"):
                    self.archivio.registra_nome_topic(
                        chat_id, messaggio.get("message_thread_id"),
                        servizio["name"])
                    return
            if modificato:
                self._gestisci_modifica_gruppo(messaggio, chat_id, mittente)
            elif self._file_video(messaggio):
                self._indicizza(messaggio, chat_id, tipo)
            elif testo and not testo.startswith("/") \
                    and not _PATTERN_CARTELLA.match(testo):
                self._ricorda_precedente(messaggio, chat_id, mittente, testo)
            elif not testo:
                # Foto/documento/audio con caption: è la scheda che precede
                # il video (es. locandina + trama, poi film senza caption).
                caption = (messaggio.get("caption") or "").strip()
                self._ricorda_precedente(messaggio, chat_id, mittente, caption)
            return

        if tipo == "private":
            if not self._utente_ok(mittente):
                self._messaggio(chat_id, "Non sei autorizzato a usare questo bot.")
                return
            if self._file_video(messaggio):
                # Import manuale: video (anche inoltrato) mandato in privato.
                frase = self._indicizza(messaggio, chat_id, tipo) or ""
                categoria = self.archivio.cartella_import(chat_id, mittente)
                self._messaggio(
                    chat_id,
                    f"Video importato in archivio." + (f"\nDescrizione: {frase}" if frase
                    else "\nSenza descrizione: aggiungi una caption o manda prima un messaggio di testo.")
                    + (f"\n📁 {categoria}" if categoria != SENZA_CARTELLA else ""),
                )
                return
            if testo:
                marcatore_topic = _PATTERN_TOPIC.match(testo)
                if marcatore_topic:
                    self.archivio.registra_nome_topic(
                        int(marcatore_topic.group(1)),
                        int(marcatore_topic.group(2)),
                        marcatore_topic.group(3))
                    self._messaggio(
                        chat_id,
                        f"📁 Topic rinominato: {marcatore_topic.group(3).strip()}")
                    return
                marcatore = _PATTERN_CARTELLA.match(testo)
                if marcatore:
                    # Marcatore del lettore cronologia: i prossimi video
                    # importati vanno in questa cartella finché cambia.
                    categoria = Archivio._categoria_pulita(marcatore.group(1))
                    self.archivio.ricorda_cartella_import(
                        chat_id, mittente, categoria,
                        messaggio.get("date") or int(time.time()))
                    self._messaggio(chat_id, f"📁 Cartella import: {categoria}")
                    return
                # Ricorda anche in privato: può essere la descrizione del
                # prossimo video importato.
                if not testo.startswith("/"):
                    self._ricorda_precedente(messaggio, chat_id, mittente, testo)
                self._comando_o_ricerca(chat_id, testo, mittente)
            else:
                # Foto/media con caption in privato: scheda per il prossimo
                # video importato, senza rispondere nulla.
                caption = (messaggio.get("caption") or "").strip()
                self._ricorda_precedente(messaggio, chat_id, mittente, caption)

    def _comando_o_ricerca(self, chat_id, testo, utente_id=None):
        if testo.startswith("/"):
            comando, _, resto = testo[1:].partition(" ")
            comando = comando.split("@")[0].lower()
            resto = resto.strip()
            if comando == "start":
                self._manda_menu(chat_id)
            elif comando == "aiuto":
                self._messaggio(chat_id, (
                    "Ciao! Indicizzo i video del gruppo e li ritrovo per descrizione.\n\n"
                    "• /cerca <parole> — cerca un video (o scrivi direttamente le parole)\n"
                    "• /cartelle — sfoglia per cartella (Serie tv, Film natalizi…)\n"
                    "• /serie — cartelle delle serie per stagione (cerca Chuck e trovi le stagioni)\n"
                    "• /continua — riprendi le serie che stai guardando\n"
                    "• /preferiti — film salvati da guardare dopo (⭐ sul film)\n"
                    "• /cerca Film natalizi: grinch — cerca solo in una cartella\n"
                    "• /ultimi — ultimi video indicizzati\n"
                    "• /quanti — quanti video in archivio\n\n"
                    "Puoi anche inoltrarmi un video qui in privato per importarlo."
                ))
            elif comando == "cerca":
                self.cerca_e_rispondi(chat_id, resto, utente_id)
            elif comando == "cartelle":
                self._mostra_cartelle(chat_id)
            elif comando == "serie":
                self._mostra_serie(chat_id, utente_id)
            elif comando == "continua":
                self._mostra_continua(chat_id, utente_id)
            elif comando == "preferiti":
                self._mostra_preferiti(chat_id, utente_id)
            elif comando == "ultimi":
                righe = self.archivio.ultimi(200)
                if righe:
                    self._lista_raggruppata(chat_id, righe, "Ultimi video indicizzati:")
                else:
                    self._messaggio(chat_id, "Archivio vuoto: nessun video indicizzato finora.")
            elif comando == "quanti":
                self._messaggio(chat_id, f"In archivio ci sono {self.archivio.quanti()} video.")
            else:
                self._messaggio(chat_id, "Comando non riconosciuto. Prova /aiuto.")
        else:
            self.cerca_e_rispondi(chat_id, testo, utente_id)

    def _gestisci_callback(self, callback):
        dati = callback.get("data") or ""
        messaggio = callback.get("message") or {}
        chat = messaggio.get("chat") or {}
        # I pulsanti esistono solo in privato: in gruppo il bot è
        # invisibile e non reagisce a nulla.
        if chat.get("type") != "private":
            return
        chat_id = chat.get("id")
        mittente = (callback.get("from") or {}).get("id")
        self.invia("answerCallbackQuery", {"callback_query_id": callback.get("id")})
        if not self._utente_ok(mittente) or chat_id is None:
            return
        if dati.startswith("menu:"):
            scelta = dati.split(":", 1)[1]
            if scelta == "home":
                self._manda_menu(chat_id)
            elif scelta == "preferiti":
                self._mostra_preferiti(chat_id, mittente)
            elif scelta == "cerca":
                self._messaggio(chat_id, "🔍 Scrivi il titolo o qualche parola del film che cerchi.")
            elif scelta == "cartelle":
                self._mostra_cartelle(chat_id)
            elif scelta == "serie":
                self._mostra_serie(chat_id, mittente)
            elif scelta == "continua":
                self._mostra_continua(chat_id, mittente)
            elif scelta == "ultimi":
                righe = self.archivio.ultimi(200)
                if righe:
                    self._lista_raggruppata(chat_id, righe, "🆕 Ultimi video indicizzati:")
                else:
                    self._messaggio(chat_id, "Archivio vuoto.")
        elif dati.startswith(("scheda:", "video:")):
            parti = dati.split(":")
            try:
                riga = self.archivio.per_id(int(parti[1]))
                origine = ((int(parti[2]), int(parti[3]))
                           if len(parti) > 3 else None)
            except ValueError:
                riga, origine = None, None
            if dati.startswith("scheda:"):
                if riga:
                    self._manda_scheda(chat_id, riga, mittente, origine)
            elif riga:
                self._manda_video(chat_id, riga, mittente, origine)
            else:
                self._messaggio(chat_id, "Questo video non è più in archivio.")
        elif dati.startswith("pref:"):
            try:
                video_id = int(dati.split(":", 1)[1])
            except ValueError:
                video_id = None
            if video_id is not None and self.archivio.per_id(video_id):
                dentro = self.archivio.imposta_preferito(mittente, video_id)
                self._messaggio(
                    chat_id,
                    "⭐ Aggiunto ai preferiti: lo trovi in /preferiti."
                    if dentro else "Rimosso dai preferiti.")
        elif dati.startswith("nonvisto:"):
            try:
                video_id = int(dati.split(":", 1)[1])
            except ValueError:
                video_id = None
            if video_id is not None:
                self.archivio.segna_visto(mittente, video_id, False)
                self._messaggio(chat_id, "↩️ Segnato come non visto.")
        elif dati.startswith("serie:"):
            parti_serie = dati.split(":")
            gruppo = self.archivio.gruppo_serie_da_id(parti_serie[1])
            try:
                pagina_serie = max(0, int(parti_serie[2])) if len(parti_serie) > 2 else 0
            except ValueError:
                pagina_serie = 0
            if not gruppo:
                self._messaggio(chat_id, "Questa serie non è più in archivio.")
                return
            prossimo_id = next(
                (r["id"] for _, _, r in gruppo["episodi"]
                 if not self.archivio.ha_visto(mittente, r["id"])), None)
            pulsanti = []
            inizio = pagina_serie * 50
            for _, etichetta, riga in gruppo["episodi"][inizio:inizio + 50]:
                if self.archivio.ha_visto(mittente, riga["id"]):
                    prefisso = "✅ "
                elif riga["id"] == prossimo_id:
                    prefisso = "▶️ "
                else:
                    prefisso = ""
                pulsanti.append([{
                    "text": f"{prefisso}{etichetta}"[:60],
                    "callback_data": f"video:{riga['id']}",
                }])
            visti = self.archivio.quanti_visti(mittente, gruppo)
            testo = (f"📁 {gruppo['nome']} — {len(gruppo['episodi'])} episodi"
                     + (f", visti {visti}" if visti else "")
                     + ". Tocca un episodio per riceverlo.")
            pagine = (len(gruppo["episodi"]) + 49) // 50
            if pagine > 1:
                testo += f"\nPagina {pagina_serie + 1} di {pagine}."
                navigazione = []
                if pagina_serie > 0:
                    navigazione.append({
                        "text": "⬅️ Episodi prima",
                        "callback_data": f"serie:{gruppo['id']}:{pagina_serie - 1}"})
                if pagina_serie + 1 < pagine:
                    navigazione.append({
                        "text": "Episodi dopo ➡️",
                        "callback_data": f"serie:{gruppo['id']}:{pagina_serie + 1}"})
                pulsanti.append(navigazione)
            pulsanti.append([{"text": "⬅️ Indietro",
                              "callback_data": "menu:serie"}])
            self._messaggio(chat_id, testo, pulsanti)
        elif dati.startswith("cartella:"):
            parti = dati.split(":")
            try:
                cartella_id = int(parti[1])
                nome = self.archivio.nome_cartella_da_id(cartella_id)
                pagina = int(parti[2]) if len(parti) > 2 else 0
            except (ValueError, IndexError):
                cartella_id, nome, pagina = -1, "", 0
            if cartella_id == 0 or not nome:
                # Vecchio pulsante Archivio storico: la cartella non
                # esiste più, mostra l'elenco aggiornato.
                self._mostra_cartelle(chat_id)
                return
            righe = self.archivio.per_cartella(nome, limite=100000)
            if righe:
                self._lista_raggruppata(
                    chat_id, righe,
                    f"📁 {self._nome_cartella_mostrato(nome)} — sfoglia il catalogo:",
                    indietro="menu:cartelle", pagina=pagina,
                    prefisso_pagina=f"cartella:{cartella_id}")
            else:
                self._messaggio(chat_id, "Questa cartella è vuota.")



def esegui_sessione(bot, archivio, chiama_updates, *, secondi=None,
                    orologio=time.monotonic, dormi=time.sleep):
    """Polling getUpdates: infinito, oppure per `secondi` (sessione Actions).

    chiama_updates(offset, timeout) -> lista update (mockabile nei test).
    Lo stato viene salvato dopo ogni giro di update ricevuti e alla fine.
    Ritorna il nuovo offset.
    """
    offset = int(archivio.get_meta("offset", "0") or 0)
    scadenza = None if secondi is None else orologio() + secondi
    # stato.json pesa ~45 MB: riscriverlo a ogni giro di update blocca
    # le risposte per circa un secondo. Salvataggio al massimo ogni
    # 20 secondi durante la sessione, sempre alla fine.
    ultimo_salvataggio = orologio()
    print(f"Polling avviato, offset iniziale {offset}.", flush=True)
    while True:
        if scadenza is not None:
            rimanenti = scadenza - orologio()
            if rimanenti <= 0:
                break
            timeout = max(1, min(50, int(rimanenti)))
        else:
            timeout = 50
        try:
            updates = chiama_updates(offset, timeout) or []
        except (urllib.error.URLError, RuntimeError, TimeoutError) as errore:
            print(f"getUpdates: {errore}; riprovo tra 5 secondi")
            dormi(5 if scadenza is None else max(0, min(5, scadenza - orologio())))
            continue
        if updates:
            tipi = []
            for u in updates:
                m = u.get("message") or {}
                tipi.append((m.get("chat") or {}).get("type")
                            or ("callback" if u.get("callback_query") else "?"))
            print(f"Ricevuti {len(updates)} update: {tipi}", flush=True)
        for update in updates:
            offset = max(offset, update["update_id"] + 1)
            try:
                bot.gestisci_update(update)
            except Exception as errore:
                print(f"Errore su update {update.get('update_id')}: {errore}",
                      flush=True)
        if updates:
            archivio.set_meta("offset", str(offset))
            if orologio() - ultimo_salvataggio >= 20:
                archivio.salva()
                ultimo_salvataggio = orologio()
    archivio.salva()
    return offset


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="Bot cerca-video")
    parser.add_argument("--sessione", type=int, default=None, metavar="SECONDI",
                        help="ascolta per N secondi e poi esce (GitHub Actions)")
    args = parser.parse_args(argv)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Manca TELEGRAM_BOT_TOKEN (vedi README.md).")
    percorso_stato = os.environ.get("STATO_PATH", str(BASE / "stato.json"))
    archivio = Archivio(percorso_stato)
    bot = Bot(
        archivio,
        lambda metodo, parametri: tg_chiamata(token, metodo, parametri),
        gruppi_consentiti=_ids_da_env("GRUPPI_CONSENTITI"),
        utenti_consentiti=_ids_da_env("UTENTI_CONSENTITI"),
        finestra_secondi=int(os.environ.get("FINESTRA_DESCRIZIONE_SECONDI", "600")),
        richiedi_stesso_mittente=os.environ.get("RICHIEDI_STESSO_MITTENTE", "1") != "0",
        scadenza_titolo_secondi=int(os.environ.get("TITOLO_CORRENTE_SECONDI", "3600")),
    )
    # Menu solo in privato e pulizia degli scope di gruppo: il menu
    # non deve bloccare l'avvio, gli errori sono già gestiti dentro.
    imposta_menu_comandi(lambda metodo, parametri: tg_chiamata(token, metodo, parametri))
    # Diagnostica: se un webhook è impostato, getUpdates non riceve nulla.
    try:
        info = tg_chiamata(token, "getWebhookInfo", {})
        print(f"Webhook: url={info.get('url') or '(nessuno)'} "
              f"pending={info.get('pending_update_count')} "
              f"ultimo_errore={info.get('last_error_message') or '-'}",
              flush=True)
        io_bot = tg_chiamata(token, "getMe", {})
        print(f"Bot: @{io_bot.get('username')} id={io_bot.get('id')}",
              flush=True)
    except Exception as errore:
        print(f"Diagnostica avvio fallita: {errore}", flush=True)
    if args.sessione:
        print(f"Sessione di {args.sessione} secondi avviata.", flush=True)
    else:
        print("Bot avviato. Ctrl+C per fermarlo.", flush=True)
    esegui_sessione(
        bot, archivio,
        lambda offset, timeout: tg_chiamata(token, "getUpdates", {
            "offset": offset,
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }),
        secondi=args.sessione,
    )
    if args.sessione:
        print(f"Sessione finita. Video in archivio: {archivio.quanti()}.")

if __name__ == "__main__":
    main()
