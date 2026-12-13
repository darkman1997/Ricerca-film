#!/usr/bin/env python3
"""Bot Telegram per indicizzare video di un gruppo e ritrovarli per descrizione.

Solo libreria standard. Vedi README.md per configurazione e limiti.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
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
    {"command": "ultimi", "description": "Mostra gli ultimi video indicizzati"},
    {"command": "quanti", "description": "Quanti video ci sono in archivio"},
    {"command": "aiuto", "description": "Mostra l'aiuto"},
]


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
    # Prima riga non vuota, se l'a capo arriva prima della punteggiatura.
    righe = [r.strip() for r in pulito.splitlines() if r.strip()]
    candidato = righe[0] if righe else ""
    match = re.search(r"(?<!\d)[.!?…]+(?=\s|$)|(?<=\d)[.!?…]+(?=\s|$)", candidato)
    if match:
        candidato = candidato[: match.end()]
    candidato = re.sub(r"\s+", " ", candidato).strip(" -–—|")
    return candidato[:300].strip()


class Archivio:
    def __init__(self, percorso: str | Path):
        self.conn = sqlite3.connect(str(percorso))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS video (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id TEXT NOT NULL,
                file_unique_id TEXT NOT NULL UNIQUE,
                prima_frase TEXT NOT NULL DEFAULT '',
                descrizione TEXT NOT NULL DEFAULT '',
                descrizione_norm TEXT NOT NULL DEFAULT '',
                gruppo_id INTEGER,
                message_id INTEGER,
                media_group_id TEXT,
                data INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ultimi_testi (
                chat_id INTEGER PRIMARY KEY,
                testo TEXT NOT NULL,
                mittente_id INTEGER,
                message_id INTEGER,
                data INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
                chiave TEXT PRIMARY KEY,
                valore TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def salva_video(self, *, file_id, file_unique_id, descrizione, gruppo_id,
                    message_id, media_group_id, data) -> tuple[int, bool]:
        """Ritorna (id, nuovo). Deduplica per file_unique_id.

        Se il video era già presente senza descrizione e ora ne ha una,
        la descrizione viene completata.
        """
        frase = prima_frase(descrizione)
        esistente = self.conn.execute(
            "SELECT id, descrizione FROM video WHERE file_unique_id = ?",
            (file_unique_id,),
        ).fetchone()
        if esistente:
            if descrizione and not esistente["descrizione"]:
                self.conn.execute(
                    "UPDATE video SET prima_frase=?, descrizione=?, descrizione_norm=? WHERE id=?",
                    (frase, descrizione, normalizza(descrizione), esistente["id"]),
                )
                self.conn.commit()
            return esistente["id"], False
        cur = self.conn.execute(
            """INSERT INTO video
               (file_id, file_unique_id, prima_frase, descrizione, descrizione_norm,
                gruppo_id, message_id, media_group_id, data)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (file_id, file_unique_id, frase, descrizione, normalizza(descrizione),
             gruppo_id, message_id, media_group_id, data),
        )
        self.conn.commit()
        return cur.lastrowid, True

    def completa_album(self, gruppo_id, media_group_id, descrizione) -> None:
        """Applica la descrizione agli altri video dello stesso album senza descrizione."""
        if not media_group_id or not descrizione:
            return
        self.conn.execute(
            """UPDATE video SET prima_frase=?, descrizione=?, descrizione_norm=?
               WHERE gruppo_id=? AND media_group_id=? AND descrizione=''""",
            (prima_frase(descrizione), descrizione, normalizza(descrizione),
             gruppo_id, media_group_id),
        )
        self.conn.commit()

    def descrizione_album(self, gruppo_id, media_group_id) -> str:
        if not media_group_id:
            return ""
        riga = self.conn.execute(
            """SELECT descrizione FROM video
               WHERE gruppo_id=? AND media_group_id=? AND descrizione<>''
               ORDER BY id LIMIT 1""",
            (gruppo_id, media_group_id),
        ).fetchone()
        return riga["descrizione"] if riga else ""

    def ricorda_testo(self, chat_id, testo, mittente_id, message_id, data) -> None:
        self.conn.execute(
            """INSERT INTO ultimi_testi (chat_id, testo, mittente_id, message_id, data)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(chat_id) DO UPDATE SET testo=excluded.testo,
                   mittente_id=excluded.mittente_id, message_id=excluded.message_id,
                   data=excluded.data""",
            (chat_id, testo, mittente_id, message_id, data),
        )
        self.conn.commit()

    def ultimo_testo(self, chat_id):
        return self.conn.execute(
            "SELECT * FROM ultimi_testi WHERE chat_id = ?", (chat_id,)
        ).fetchone()

    def cerca(self, query: str, limite: int = 10) -> list[sqlite3.Row]:
        parole = normalizza(query).split()
        if not parole:
            return []
        righe = self.conn.execute("SELECT * FROM video WHERE descrizione_norm <> ''").fetchall()
        risultati = []
        query_norm = " ".join(parole)
        for riga in righe:
            testo = riga["descrizione_norm"]
            parole_testo = set(testo.split())
            if not all(p in parole_testo or p in testo for p in parole):
                continue
            frase_norm = normalizza(riga["prima_frase"])
            punteggio = 0
            if query_norm in frase_norm:
                punteggio += 100
            elif query_norm in testo:
                punteggio += 50
            punteggio += sum(10 for p in parole if p in set(frase_norm.split()))
            risultati.append((punteggio, riga["data"], riga["id"], riga))
        risultati.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        return [r for *_ , r in risultati[:limite]]

    def ultimi(self, limite: int = 10) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM video ORDER BY data DESC, id DESC LIMIT ?", (limite,)
        ).fetchall()

    def per_id(self, video_id: int):
        return self.conn.execute("SELECT * FROM video WHERE id = ?", (video_id,)).fetchone()

    def quanti(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM video").fetchone()["n"]

    def get_meta(self, chiave: str, default: str = "") -> str:
        riga = self.conn.execute("SELECT valore FROM meta WHERE chiave=?", (chiave,)).fetchone()
        return riga["valore"] if riga else default

    def set_meta(self, chiave: str, valore: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (chiave, valore) VALUES (?, ?) "
            "ON CONFLICT(chiave) DO UPDATE SET valore=excluded.valore",
            (chiave, valore),
        )
        self.conn.commit()


def tg_chiamata(token: str, metodo: str, parametri: dict | None = None) -> dict:
    dati = json.dumps(parametri or {}).encode("utf-8")
    richiesta = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{metodo}",
        data=dati,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(richiesta, timeout=70) as risposta:
        corpo = json.loads(risposta.read().decode("utf-8"))
    if not corpo.get("ok"):
        raise RuntimeError(f"Telegram {metodo}: {corpo.get('description', corpo)}")
    return corpo.get("result")


class Bot:
    def __init__(self, archivio: Archivio, invia, *, gruppi_consentiti=None,
                 utenti_consentiti=None, finestra_secondi=600,
                 richiedi_stesso_mittente=True):
        """invia(metodo, parametri) -> risultato Bot API (mockabile nei test)."""
        self.archivio = archivio
        self.invia = invia
        self.gruppi_consentiti = gruppi_consentiti or set()
        self.utenti_consentiti = utenti_consentiti or set()
        self.finestra_secondi = finestra_secondi
        self.richiedi_stesso_mittente = richiedi_stesso_mittente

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

    def _manda_video(self, chat_id, riga):
        return self.invia("sendVideo", {
            "chat_id": chat_id,
            "video": riga["file_id"],
            "caption": riga["prima_frase"] or "Video senza descrizione",
        })

    def _lista(self, chat_id, righe, titolo):
        pulsanti = []
        for i, riga in enumerate(righe, 1):
            etichetta = f"{i}. {riga['prima_frase'] or 'Senza descrizione'}"[:60]
            pulsanti.append([{"text": etichetta, "callback_data": f"video:{riga['id']}"}])
        self._messaggio(chat_id, titolo, pulsanti)

    # -- ricerca ----------------------------------------------------------
    def cerca_e_rispondi(self, chat_id, query):
        query = (query or "").strip()
        if not query:
            self._messaggio(chat_id, "Scrivi cosa cercare, es. /cerca gatto sul tetto")
            return
        risultati = self.archivio.cerca(query)
        if not risultati:
            self._messaggio(
                chat_id,
                f"Nessun video trovato per «{query}». "
                "Prova con altre parole della descrizione.",
            )
        elif len(risultati) == 1:
            self._manda_video(chat_id, risultati[0])
        else:
            self._lista(chat_id, risultati,
                        f"Ho trovato {len(risultati)} video per «{query}». Quale vuoi?")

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

    def _descrizione_per(self, messaggio, chat_id):
        caption = (messaggio.get("caption") or "").strip()
        if caption:
            return caption
        descrizione_album = self.archivio.descrizione_album(
            chat_id, messaggio.get("media_group_id"))
        if descrizione_album:
            return descrizione_album
        precedente = self.archivio.ultimo_testo(chat_id)
        if not precedente:
            return ""
        data_video = messaggio.get("date") or 0
        if not (0 <= data_video - precedente["data"] <= self.finestra_secondi):
            return ""
        if self.richiedi_stesso_mittente:
            mittente = self._mittente(messaggio)
            if mittente is not None and precedente["mittente_id"] is not None \
                    and mittente != precedente["mittente_id"]:
                return ""
        return precedente["testo"]

    def _indicizza(self, messaggio, chat_id):
        file_video = self._file_video(messaggio)
        if not file_video:
            return False
        descrizione = self._descrizione_per(messaggio, chat_id)
        self.archivio.salva_video(
            file_id=file_video[0],
            file_unique_id=file_video[1],
            descrizione=descrizione,
            gruppo_id=chat_id,
            message_id=messaggio.get("message_id"),
            media_group_id=messaggio.get("media_group_id"),
            data=messaggio.get("date") or int(time.time()),
        )
        # Se la caption è arrivata su un elemento dell'album, completa gli altri.
        if messaggio.get("caption"):
            self.archivio.completa_album(
                chat_id, messaggio.get("media_group_id"), descrizione)
        return True

    # -- update -----------------------------------------------------------
    def gestisci_update(self, update: dict):
        callback = update.get("callback_query")
        if callback:
            self._gestisci_callback(callback)
            return
        messaggio = update.get("message")
        if not messaggio:
            return
        chat = messaggio.get("chat") or {}
        chat_id = chat.get("id")
        tipo = chat.get("type")
        mittente = self._mittente(messaggio)
        testo = (messaggio.get("text") or "").strip()

        if tipo in ("group", "supergroup"):
            if not self._gruppo_ok(chat_id):
                return
            if self._file_video(messaggio):
                self._indicizza(messaggio, chat_id)
            elif testo and not testo.startswith("/"):
                self.archivio.ricorda_testo(
                    chat_id, testo, mittente, messaggio.get("message_id"),
                    messaggio.get("date") or int(time.time()))
            return

        if tipo == "private":
            if not self._utente_ok(mittente):
                self._messaggio(chat_id, "Non sei autorizzato a usare questo bot.")
                return
            if self._file_video(messaggio):
                # Import manuale: video (anche inoltrato) mandato in privato.
                self._indicizza(messaggio, chat_id)
                descrizione = self._descrizione_per(messaggio, chat_id)
                frase = prima_frase(descrizione)
                self._messaggio(
                    chat_id,
                    f"Video importato in archivio." + (f"\nDescrizione: {frase}" if frase
                    else "\nSenza descrizione: aggiungi una caption o manda prima un messaggio di testo."),
                )
                return
            if testo:
                # Ricorda anche in privato: può essere la descrizione del
                # prossimo video importato.
                if not testo.startswith("/"):
                    self.archivio.ricorda_testo(
                        chat_id, testo, mittente, messaggio.get("message_id"),
                        messaggio.get("date") or int(time.time()))
                self._comando_o_ricerca(chat_id, testo)

    def _comando_o_ricerca(self, chat_id, testo):
        if testo.startswith("/"):
            comando, _, resto = testo[1:].partition(" ")
            comando = comando.split("@")[0].lower()
            resto = resto.strip()
            if comando in ("start", "aiuto"):
                self._messaggio(chat_id, (
                    "Ciao! Indicizzo i video del gruppo e li ritrovo per descrizione.\n\n"
                    "• /cerca <parole> — cerca un video (o scrivi direttamente le parole)\n"
                    "• /ultimi — ultimi video indicizzati\n"
                    "• /quanti — quanti video in archivio\n\n"
                    "Puoi anche inoltrarmi un video qui in privato per importarlo."
                ))
            elif comando == "cerca":
                self.cerca_e_rispondi(chat_id, resto)
            elif comando == "ultimi":
                righe = self.archivio.ultimi()
                if righe:
                    self._lista(chat_id, righe, "Ultimi video indicizzati:")
                else:
                    self._messaggio(chat_id, "Archivio vuoto: nessun video indicizzato finora.")
            elif comando == "quanti":
                self._messaggio(chat_id, f"In archivio ci sono {self.archivio.quanti()} video.")
            else:
                self._messaggio(chat_id, "Comando non riconosciuto. Prova /aiuto.")
        else:
            self.cerca_e_rispondi(chat_id, testo)

    def _gestisci_callback(self, callback):
        dati = callback.get("data") or ""
        messaggio = callback.get("message") or {}
        chat_id = (messaggio.get("chat") or {}).get("id")
        mittente = (callback.get("from") or {}).get("id")
        self.invia("answerCallbackQuery", {"callback_query_id": callback.get("id")})
        if not self._utente_ok(mittente) or chat_id is None:
            return
        if dati.startswith("video:"):
            try:
                riga = self.archivio.per_id(int(dati.split(":", 1)[1]))
            except ValueError:
                riga = None
            if riga:
                self._manda_video(chat_id, riga)
            else:
                self._messaggio(chat_id, "Questo video non è più in archivio.")


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Manca TELEGRAM_BOT_TOKEN (vedi README.md).")
    percorso_db = os.environ.get("DB_PATH", str(BASE / "archivio.db"))
    archivio = Archivio(percorso_db)
    bot = Bot(
        archivio,
        lambda metodo, parametri: tg_chiamata(token, metodo, parametri),
        gruppi_consentiti=_ids_da_env("GRUPPI_CONSENTITI"),
        utenti_consentiti=_ids_da_env("UTENTI_CONSENTITI"),
        finestra_secondi=int(os.environ.get("FINESTRA_DESCRIZIONE_SECONDI", "600")),
        richiedi_stesso_mittente=os.environ.get("RICHIEDI_STESSO_MITTENTE", "1") != "0",
    )
    try:
        tg_chiamata(token, "setMyCommands", {"commands": COMANDI})
    except Exception as errore:  # il menu non deve bloccare l'avvio
        print(f"setMyCommands fallito: {errore}")
    offset = int(archivio.get_meta("offset", "0") or 0)
    print("Bot avviato. Ctrl+C per fermarlo.")
    while True:
        try:
            updates = tg_chiamata(token, "getUpdates", {
                "offset": offset,
                "timeout": 50,
                "allowed_updates": ["message", "callback_query"],
            }) or []
        except (urllib.error.URLError, RuntimeError, TimeoutError) as errore:
            print(f"getUpdates: {errore}; riprovo tra 5 secondi")
            time.sleep(5)
            continue
        for update in updates:
            offset = max(offset, update["update_id"] + 1)
            try:
                bot.gestisci_update(update)
            except Exception as errore:
                print(f"Errore su update {update.get('update_id')}: {errore}")
        if updates:
            archivio.set_meta("offset", str(offset))


if __name__ == "__main__":
    main()
