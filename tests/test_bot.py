import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import (  # noqa: E402
    COMANDI, Archivio, Bot, esegui_sessione, imposta_menu_comandi,
    analizza_episodio, cartella_storico, etichetta_episodio, normalizza,
    prima_frase,
)

GRUPPO = -100123
UTENTE = 42
ALTRO = 99
T0 = 1_700_000_000


def msg_video(chat_id=GRUPPO, tipo="supergroup", mittente=UTENTE, data=T0,
              caption=None, unique="u1", media_group=None, documento=False,
              animazione=False, thread=None):
    m = {
        "message_id": abs(hash(unique)) % 100000,
        "date": data,
        "chat": {"id": chat_id, "type": tipo},
        "from": {"id": mittente},
    }
    if thread is not None:
        m["message_thread_id"] = thread
    if caption:
        m["caption"] = caption
    if media_group:
        m["media_group_id"] = media_group
    if animazione:
        m["animation"] = {"file_id": "gif", "file_unique_id": unique}
    elif documento:
        m["document"] = {"file_id": "doc-" + unique, "file_unique_id": unique,
                         "mime_type": "video/mp4", "file_name": "film.mp4"}
    else:
        m["video"] = {"file_id": "vid-" + unique, "file_unique_id": unique}
    return {"message": m}


def msg_testo(testo, chat_id=GRUPPO, tipo="supergroup", mittente=UTENTE, data=T0,
              thread=None):
    m = {
        "message_id": 1, "date": data,
        "chat": {"id": chat_id, "type": tipo},
        "from": {"id": mittente}, "text": testo,
    }
    if thread is not None:
        m["message_thread_id"] = thread
    return {"message": m}


CAPTION_ICEBLADE = (
    "The Iceblade Sorcerer Shall Rule the World (2023) SUB ITA\n\n"
    "#avventura\n\nTRAMA:\n\n"
    "Ray White, il mago più potente del mondo, che si iscrive "
    "all'Accademia Arnold sotto falsa identità."
)
TITOLO_ICEBLADE = "The Iceblade Sorcerer Shall Rule the World (2023) SUB ITA"

CAPTION_BLUE_CAVE = (
    "Blue Cave (2024)\n\n#DRAMMATICO\n\nTRAMA:\n\n"
    "Cem, un ufficiale della Marina, intraprende una spedizione verso "
    "il sito archeologico preferito della donna della sua vita, Alara: la "
    "Grotta Azzurra, per sentirsi vicino a lei."
)


def msg_foto(caption=CAPTION_BLUE_CAVE, chat_id=GRUPPO, tipo="supergroup",
             mittente=UTENTE, data=T0, thread=None):
    m = {
        "message_id": 2, "date": data,
        "chat": {"id": chat_id, "type": tipo},
        "from": {"id": mittente},
        "photo": [{"file_id": "foto1", "file_unique_id": "foto-u1"}],
        "caption": caption,
    }
    if thread is not None:
        m["message_thread_id"] = thread
    return {"message": m}


class Base(unittest.TestCase):
    def setUp(self):
        self.archivio = Archivio(":memory:")
        self.chiamate = []
        self.bot = Bot(self.archivio, self._invia)

    def _invia(self, metodo, parametri):
        self.chiamate.append((metodo, parametri))
        return {}

    def metodi(self):
        return [m for m, _ in self.chiamate]

    def ultimo_testo(self):
        for metodo, p in reversed(self.chiamate):
            if metodo == "sendMessage":
                return p["text"]
        return ""


class TestPrimaFrase(unittest.TestCase):
    def test_punteggiatura(self):
        self.assertEqual(prima_frase("Il gatto sale sul tetto. Poi scende."),
                         "Il gatto sale sul tetto.")
        self.assertEqual(prima_frase("Che gol! Da vedere tutto"), "Che gol!")
        self.assertEqual(prima_frase("Davvero? Sì"), "Davvero?")

    def test_a_capo(self):
        self.assertEqual(prima_frase("Prima riga senza punto\nSeconda riga"),
                         "Prima riga senza punto")

    def test_link_ed_emoji(self):
        self.assertEqual(prima_frase("Guarda https://example.com/x il cane 🐶 corre. Fine"),
                         "Guarda il cane 🐶 corre.")

    def test_decimale_e_vuoto(self):
        self.assertEqual(prima_frase("Versione 1.5 del video. Altro"),
                         "Versione 1.5 del video.")
        self.assertEqual(prima_frase(""), "")
        self.assertEqual(prima_frase("  \n "), "")

    def test_scheda_film_titolo_prima_riga(self):
        # Caso reale gruppo Film: locandina con caption lunga.
        self.assertEqual(prima_frase(CAPTION_BLUE_CAVE), "Blue Cave (2024)")

    def test_normalizza_accenti(self):
        self.assertEqual(normalizza("Città perché LÀ"), "citta perche la")


class TestIndicizzazione(Base):
    def test_caption(self):
        self.bot.gestisci_update(msg_video(caption="Il gatto sul tetto. Bellissimo"))
        righe = self.archivio.ultimi()
        self.assertEqual(len(righe), 1)
        self.assertEqual(righe[0]["prima_frase"], "Il gatto sul tetto.")

    def test_messaggio_precedente(self):
        self.bot.gestisci_update(msg_testo("Il cane corre nel parco. Guardate", data=T0))
        self.bot.gestisci_update(msg_video(data=T0 + 60))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"],
                         "Il cane corre nel parco.")

    def test_precedente_troppo_vecchio(self):
        self.bot.gestisci_update(msg_testo("Vecchia descrizione.", data=T0))
        self.bot.gestisci_update(msg_video(data=T0 + 3600))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")

    def test_precedente_altro_mittente(self):
        self.bot.gestisci_update(msg_testo("Descrizione di un altro.", mittente=ALTRO, data=T0))
        self.bot.gestisci_update(msg_video(mittente=UTENTE, data=T0 + 60))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")

    def test_caption_vince_sul_precedente(self):
        self.bot.gestisci_update(msg_testo("Testo prima.", data=T0))
        self.bot.gestisci_update(msg_video(caption="Caption vera.", data=T0 + 10))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "Caption vera.")

    def test_foto_con_caption_poi_video_senza_caption(self):
        self.bot.gestisci_update(msg_foto(data=T0, thread=10))
        self.bot.gestisci_update(msg_video(data=T0 + 5, thread=10))
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga["prima_frase"], "Blue Cave (2024)")
        # Solo la prima frase in archivio: niente trama, niente campi extra.
        self.assertNotIn("descrizione", riga)
        self.assertNotIn("descrizione_norm", riga)
        self.assertNotIn("TRAMA", json.dumps(self.archivio.video))
        self.assertNotIn("TRAMA", json.dumps(self.archivio.ultimi_testi))
        # E si ritrova cercando il titolo in privato.
        self.chiamate.clear()
        self.bot.gestisci_update(msg_testo(
            "blue cave", chat_id=UTENTE, tipo="private", data=T0 + 60))
        self.assertIn("sendVideo", self.metodi())
        # Una parola presente solo nella trama non trova nulla.
        self.chiamate.clear()
        self.bot.gestisci_update(msg_testo(
            "Grotta Azzurra", chat_id=UTENTE, tipo="private", data=T0 + 70))
        self.assertIn("Nessun video trovato", self.ultimo_testo())
        self.assertNotIn("sendVideo", self.metodi())

    def test_caption_foto_altro_mittente_non_agganciata(self):
        self.bot.gestisci_update(msg_foto(mittente=ALTRO, data=T0))
        self.bot.gestisci_update(msg_video(mittente=UTENTE, data=T0 + 5))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")

    def test_caption_foto_troppo_vecchia_non_agganciata(self):
        self.bot.gestisci_update(msg_foto(data=T0))
        self.bot.gestisci_update(msg_video(data=T0 + 3600))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")

    def test_scheda_foto_oltre_dieci_minuti_stesso_mittente(self):
        # Caso reale 28/12/2026: scheda 10:52, video 11:05 (13 min).
        self.bot.gestisci_update(msg_foto(data=T0))
        self.bot.gestisci_update(msg_video(data=T0 + 780))
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga["prima_frase"], "Blue Cave (2024)")
        self.assertEqual(riga.get("locandina"), "foto1")

    def test_scheda_foto_oltre_finestra_altro_mittente_no(self):
        self.bot.gestisci_update(msg_foto(mittente=ALTRO, data=T0))
        self.bot.gestisci_update(msg_video(mittente=UTENTE, data=T0 + 780))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")

    def test_scheda_usata_non_si_riaggancia_oltre_finestra(self):
        self.bot.gestisci_update(msg_foto(data=T0))
        self.bot.gestisci_update(msg_video(unique="primo", data=T0 + 780))
        self.bot.gestisci_update(msg_video(unique="secondo", data=T0 + 900))
        frasi = {r["file_unique_id"]: r["prima_frase"]
                 for r in self.archivio.ultimi()}
        self.assertEqual(frasi["primo"], "Blue Cave (2024)")
        self.assertEqual(frasi["secondo"], "")

    def test_caption_scheda_aggiunta_con_modifica(self):
        # Scheda foto senza caption, video subito dopo, poi la caption
        # arriva con una modifica: il video prende il titolo vero.
        foto = msg_foto(caption="", data=T0)
        foto["message"]["message_id"] = 10
        self.bot.gestisci_update(foto)
        video = msg_video(unique="senza-titolo", data=T0 + 5)
        video["message"]["message_id"] = 11
        self.bot.gestisci_update(video)
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")
        modifica = msg_foto(data=T0)
        modifica["message"]["message_id"] = 10
        modifica["message"]["edit_date"] = T0 + 120
        self.bot.gestisci_update(
            {"edited_message": modifica["message"]})
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga["prima_frase"], "Blue Cave (2024)")
        self.assertEqual(riga.get("locandina"), "foto1")

    def test_caption_video_vince_sulla_foto_precedente(self):
        self.bot.gestisci_update(msg_foto(data=T0))
        self.bot.gestisci_update(msg_video(caption="Titolo vero.", data=T0 + 5))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "Titolo vero.")

    def test_scheda_altro_film_non_attacca_copertina(self):
        # Caso reale: scheda Caruso inoltrata, poi video Hero con
        # caption propria: niente copertina/trama di Caruso su Hero.
        self.bot.gestisci_update(msg_foto(
            caption="Caruso, zero in condotta (2001)\n\nTRAMA:\n\n"
                    "Lorenzo Caruso è uno psicologo che vive in provincia "
                    "con la figlia Giulia, con la quale non riesce ad avere "
                    "alcun dialogo.",
            data=T0))
        self.bot.gestisci_update(msg_video(
            caption="Hero (2002)", unique="hero", data=T0 + 5))
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga["prima_frase"], "Hero (2002)")
        self.assertFalse(riga.get("locandina"))
        self.assertFalse(riga.get("trama"))

    def test_episodio_x_con_spazi_ereditano_serie(self):
        # "5 x 13 titolo": la serie viene dalla scheda precedente.
        self.bot.gestisci_update(msg_foto(
            caption="Merlin (2008)\n\nTRAMA:\n\nIl giovane mago Merlino "
                    "arriva a Camelot e scopre il suo destino accanto "
                    "al principe Artù.",
            data=T0))
        self.bot.gestisci_update(msg_video(
            caption="5 x 13 il diamante del giorno ( parte 2) FINE",
            unique="merlin513", data=T0 + 5))
        riga = self.archivio.ultimi()[0]
        self.assertTrue(riga["prima_frase"].startswith("Merlin"))
        self.assertIn("5x13", riga["prima_frase"])

    def test_scheda_stesso_film_attacca_copertina(self):
        self.bot.gestisci_update(msg_foto(data=T0))
        self.bot.gestisci_update(msg_video(
            caption="Blue Cave (2024)", unique="bc", data=T0 + 5))
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga.get("locandina"), "foto1")

    def test_topic_diversi_non_si_incrocciano(self):
        self.bot.gestisci_update(msg_foto(data=T0, thread=10))
        # Video in un altro topic: la scheda del topic 10 non vale.
        self.bot.gestisci_update(msg_video(unique="altro-topic", data=T0 + 5, thread=20))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "")
        # Nello stesso topic invece si aggancia.
        self.bot.gestisci_update(msg_video(unique="stesso-topic", data=T0 + 6, thread=10))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"], "Blue Cave (2024)")

    def test_dedup(self):
        self.bot.gestisci_update(msg_video(caption="Uno.", unique="dup"))
        self.bot.gestisci_update(msg_video(caption="Uno.", unique="dup", data=T0 + 5))
        self.assertEqual(self.archivio.quanti(), 1)

    def test_album_caption_su_un_elemento(self):
        self.bot.gestisci_update(msg_video(unique="a1", media_group="alb", data=T0))
        self.bot.gestisci_update(msg_video(unique="a2", media_group="alb", data=T0 + 1,
                                           caption="Tramonto sul mare. Album"))
        self.bot.gestisci_update(msg_video(unique="a3", media_group="alb", data=T0 + 2))
        frasi = {r["file_unique_id"]: r["prima_frase"] for r in self.archivio.ultimi()}
        self.assertEqual(frasi, {"a1": "Tramonto sul mare.",
                                 "a2": "Tramonto sul mare.",
                                 "a3": "Tramonto sul mare."})

    def test_documento_video_e_animazione_esclusa(self):
        self.bot.gestisci_update(msg_video(unique="doc", documento=True, caption="Film."))
        self.bot.gestisci_update(msg_video(unique="gif", animazione=True, caption="Gif."))
        self.assertEqual(self.archivio.quanti(), 1)

    def test_gruppo_non_consentito(self):
        bot = Bot(self.archivio, self._invia, gruppi_consentiti={-999})
        bot.gestisci_update(msg_video(caption="Ignorato."))
        self.assertEqual(self.archivio.quanti(), 0)


class TestRicerca(Base):
    def setUp(self):
        super().setUp()
        self.bot.gestisci_update(msg_video(unique="v1", caption="Il gatto sul tetto della città."))
        self.bot.gestisci_update(msg_video(unique="v2", caption="Il cane nel parco.", data=T0 + 10))
        self.bot.gestisci_update(msg_video(unique="v3", caption="Gatto e cane insieme.", data=T0 + 20))
        self.chiamate.clear()

    def privato(self, testo, mittente=UTENTE):
        self.bot.gestisci_update(msg_testo(testo, chat_id=mittente, tipo="private",
                                           mittente=mittente, data=T0 + 100))

    def test_ricerca_singola_manda_video(self):
        self.privato("/cerca tetto")
        self.assertIn("sendVideo", self.metodi())
        video = [p for m, p in self.chiamate if m == "sendVideo"][0]
        self.assertEqual(video["video"], "vid-v1")
        # Senza topic: riclassificato in Film, mostrato in caption.
        self.assertEqual(video["caption"],
                         "Il gatto sul tetto della città.\n📁 Film")

    def test_ricerca_testo_libero_e_accenti(self):
        self.privato("citta gatto")
        self.assertIn("sendVideo", self.metodi())

    def test_piu_risultati_pulsanti_e_callback(self):
        self.privato("gatto")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        pulsanti = messaggio["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(pulsanti), 2)
        callback_data = pulsanti[0][0]["callback_data"]
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb1", "from": {"id": UTENTE}, "data": callback_data,
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        self.assertIn("answerCallbackQuery", self.metodi())
        self.assertIn("sendVideo", self.metodi())

    def test_nessun_risultato(self):
        self.privato("/cerca astronave")
        self.assertIn("Nessun video trovato", self.ultimo_testo())
        self.assertNotIn("sendVideo", self.metodi())

    def test_tutte_le_parole(self):
        self.privato("gatto parco")  # nessun video ha entrambe
        self.assertIn("Nessun video trovato", self.ultimo_testo())

    def test_comandi(self):
        self.privato("/quanti")
        self.assertIn("3 video", self.ultimo_testo())
        self.chiamate.clear()
        self.privato("/ultimi")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        self.assertEqual(len(messaggio["reply_markup"]["inline_keyboard"]), 3)
        self.privato("/start")
        self.assertIn("Cosa vuoi guardare", self.ultimo_testo())

    def test_utente_non_consentito(self):
        bot = Bot(self.archivio, self._invia, utenti_consentiti={UTENTE})
        bot.gestisci_update(msg_testo("gatto", chat_id=ALTRO, tipo="private",
                                      mittente=ALTRO, data=T0 + 100))
        self.assertIn("Non sei autorizzato", self.ultimo_testo())
        self.assertNotIn("sendVideo", self.metodi())


class TestImportPrivato(Base):
    def test_inoltro_con_caption(self):
        update = msg_video(chat_id=UTENTE, tipo="private", unique="imp1",
                           caption="Video importato a mano.")
        update["message"]["forward_origin"] = {"type": "channel"}
        self.bot.gestisci_update(update)
        self.assertEqual(self.archivio.quanti(), 1)
        self.assertIn("importato", self.ultimo_testo())

    def test_messaggio_precedente_in_privato(self):
        self.bot.gestisci_update(msg_testo("Descrizione scritta prima.",
                                           chat_id=UTENTE, tipo="private", data=T0))
        self.bot.gestisci_update(msg_video(chat_id=UTENTE, tipo="private",
                                           unique="imp2", data=T0 + 30))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"],
                         "Descrizione scritta prima.")


    def test_foto_con_caption_poi_video_in_privato(self):
        self.bot.gestisci_update(msg_foto(chat_id=UTENTE, tipo="private", data=T0))
        self.assertEqual(self.chiamate, [])  # nessuna risposta alla foto
        self.bot.gestisci_update(msg_video(chat_id=UTENTE, tipo="private",
                                           unique="imp3", data=T0 + 30))
        self.assertEqual(self.archivio.ultimi()[0]["prima_frase"],
                         "Blue Cave (2024)")


class TestStatoJsonESessione(Base):
    def test_persistenza_su_file(self):
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "stato.json"
            archivio = Archivio(percorso)
            bot = Bot(archivio, self._invia)
            bot.gestisci_update(msg_testo("Il cane corre. Guardate", data=T0))
            bot.gestisci_update(msg_video(data=T0 + 30))
            archivio.set_meta("offset", "123")
            archivio.salva()
            dati = json.loads(percorso.read_text(encoding="utf-8"))
            self.assertEqual(len(dati["video"]), 1)
            ricaricato = Archivio(percorso)
            self.assertEqual(ricaricato.quanti(), 1)
            self.assertEqual(ricaricato.ultimi()[0]["prima_frase"], "Il cane corre.")
            self.assertEqual(ricaricato.get_meta("offset"), "123")
            # Anche dell'ultimo testo si tiene solo la prima frase.
            self.assertEqual(ricaricato.ultimo_testo(GRUPPO)["testo"],
                             "Il cane corre.")
            self.assertNotIn("descrizione", dati["video"][0])
            # Gli id continuano senza collisioni dopo il ricaricamento.
            nuovo_id, nuovo = ricaricato.salva_video(
                file_id="f2", file_unique_id="u2", descrizione="Altro.",
                gruppo_id=GRUPPO, message_id=2, media_group_id=None, data=T0 + 40)
            self.assertTrue(nuovo)
            self.assertEqual(nuovo_id, 2)

    def test_stato_vecchio_con_trama_ripulito(self):
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "stato.json"
            percorso.write_text(json.dumps({
                "video": [{
                    "id": 1, "file_id": "f1", "file_unique_id": "u1",
                    "prima_frase": "Blue Cave (2024)",
                    "descrizione": CAPTION_BLUE_CAVE,
                    "descrizione_norm": "blue cave trama grotta azzurra",
                    "gruppo_id": GRUPPO, "message_id": 3,
                    "media_group_id": None, "data": T0,
                }],
                "ultimi_testi": {str(GRUPPO): {
                    "chat_id": GRUPPO, "thread_id": None,
                    "testo": CAPTION_BLUE_CAVE, "mittente_id": UTENTE,
                    "message_id": 2, "data": T0,
                }},
                "meta": {}, "prossimo_id": 2,
            }), encoding="utf-8")
            archivio = Archivio(percorso)
            riga = archivio.ultimi()[0]
            self.assertEqual(riga["prima_frase"], "Blue Cave (2024)")
            self.assertNotIn("descrizione", riga)
            self.assertNotIn("descrizione_norm", riga)
            self.assertEqual(archivio.ultimo_testo(GRUPPO)["testo"],
                             "Blue Cave (2024)")
            self.assertEqual(len(archivio.cerca("blue cave")), 1)
            self.assertEqual(archivio.cerca("Grotta Azzurra"), [])
            # Il salvataggio riscrive lo stato senza trama.
            archivio.salva()
            salvato = percorso.read_text(encoding="utf-8")
            self.assertNotIn("TRAMA", salvato)
            self.assertNotIn("descrizione", salvato)

    def test_sessione_limitata(self):
        # Orologio finto: ogni giro avanza di 100 secondi, sessione da 250.
        tempo = [0.0]
        giri = []

        def chiama_updates(offset, timeout):
            giri.append((offset, timeout))
            tempo[0] += 100
            if len(giri) == 1:
                update = msg_video(caption="Video di sessione.")
                update["update_id"] = 7
                return [update]
            return []

        offset = esegui_sessione(
            self.bot, self.archivio, chiama_updates, secondi=250,
            orologio=lambda: tempo[0], dormi=lambda _: None)
        self.assertEqual(offset, 8)
        self.assertEqual(self.archivio.quanti(), 1)
        self.assertEqual(self.archivio.get_meta("offset"), "8")
        self.assertTrue(all(t <= 50 for _, t in giri))


class TestInvisibileNelGruppo(Base):
    def test_menu_solo_privato_e_pulizia_scope_gruppo(self):
        chiamate = []
        imposta_menu_comandi(lambda m, p: chiamate.append((m, p)))
        set_chiamate = [p for m, p in chiamate if m == "setMyCommands"]
        self.assertTrue(set_chiamate)
        for parametri in set_chiamate:
            self.assertEqual(parametri["scope"], {"type": "all_private_chats"})
            self.assertEqual(parametri["commands"], COMANDI)
        scope_cancellati = {
            (p["scope"]["type"], p.get("language_code"))
            for m, p in chiamate if m == "deleteMyCommands"
        }
        for tipo in ("default", "all_group_chats", "all_chat_administrators"):
            self.assertIn((tipo, None), scope_cancellati)
            self.assertIn((tipo, "it"), scope_cancellati)

    def test_nessuna_risposta_in_gruppo(self):
        # Comandi, menzioni e testo: silenzio totale.
        for testo in ("/start", "/cerca gatto", "/aiuto@Filmpertuttibot",
                      "ciao a tutti", "@Filmpertuttibot cerca gatto"):
            self.bot.gestisci_update(msg_testo(testo, data=T0))
        self.assertEqual(self.chiamate, [])
        # Video: indicizzato in silenzio, nessuna risposta.
        self.bot.gestisci_update(msg_video(caption="Film invisibile."))
        self.assertEqual(self.archivio.quanti(), 1)
        self.assertEqual(self.chiamate, [])

    def test_nessun_benvenuto_all_aggiunta(self):
        update = {"message": {
            "message_id": 5, "date": T0,
            "chat": {"id": GRUPPO, "type": "supergroup"},
            "from": {"id": UTENTE},
            "new_chat_members": [{"id": 123456, "is_bot": True,
                                  "username": "Filmpertuttibot"}],
        }}
        self.bot.gestisci_update(update)
        self.assertEqual(self.chiamate, [])
        self.assertEqual(self.archivio.quanti(), 0)

    def test_callback_in_gruppo_ignorato(self):
        self.bot.gestisci_update(msg_video(caption="Film."))
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-gruppo", "from": {"id": UTENTE}, "data": "video:1",
            "message": {"chat": {"id": GRUPPO, "type": "supergroup"}},
        }})
        self.assertEqual(self.chiamate, [])


class TestEpisodiAnime(Base):
    """Caso reale gruppo Anime sub ita: scheda foto + video "1x01"."""

    def frasi(self):
        return [r["prima_frase"] for r in
                sorted(self.archivio.video, key=lambda r: r["id"])]

    def test_caso_esatto_screenshot(self):
        self.bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        self.bot.gestisci_update(msg_video(caption="1x01", unique="ep1",
                                           data=T0 + 5, thread=7))
        self.assertEqual(self.frasi(), [f"{TITOLO_ICEBLADE} 1x01"])
        # Niente trama in archivio.
        self.assertNotIn("TRAMA", json.dumps(self.archivio.video))
        self.assertIn("Ray White", self.archivio.video[0]["trama"])  # scheda film
        # Ricerca per titolo e per singolo episodio.
        self.assertEqual(len(self.archivio.cerca("iceblade")), 1)
        self.assertEqual(len(self.archivio.cerca("iceblade 1x01")), 1)
        self.assertEqual(self.archivio.cerca("iceblade 1x02"), [])

    def test_sequenza_episodi_eredita_titolo(self):
        self.bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        for i, ep in enumerate(("1x01", "1x02", "1x03")):
            # Ogni episodio arriva minuti dopo il precedente, senza scheda.
            self.bot.gestisci_update(msg_video(
                caption=ep, unique=f"ep{i}", data=T0 + 60 * (i + 1), thread=7))
        self.assertEqual(self.frasi(), [f"{TITOLO_ICEBLADE} {ep}"
                                        for ep in ("1x01", "1x02", "1x03")])
        self.assertEqual(len(self.archivio.cerca("iceblade")), 3)
        trovato = self.archivio.cerca("iceblade 1x02")
        self.assertEqual(len(trovato), 1)
        self.assertTrue(trovato[0]["prima_frase"].endswith("1x02"))

    def test_nuova_scheda_cambia_titolo(self):
        self.bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        self.bot.gestisci_update(msg_video(caption="1x01", unique="a1",
                                           data=T0 + 60, thread=7))
        self.bot.gestisci_update(msg_foto(data=T0 + 120, thread=7))  # Blue Cave
        self.bot.gestisci_update(msg_video(caption="1x01", unique="b1",
                                           data=T0 + 180, thread=7))
        self.assertEqual(self.frasi(), [f"{TITOLO_ICEBLADE} 1x01",
                                        "Blue Cave (2024) 1x01"])

    def test_episodio_altro_topic_non_eredita(self):
        self.bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        self.bot.gestisci_update(msg_video(caption="1x01", unique="x1",
                                           data=T0 + 60, thread=8))
        self.assertEqual(self.frasi(), ["1x01"])

    def test_episodio_senza_scheda_solo_etichetta(self):
        self.bot.gestisci_update(msg_video(caption="1x01", unique="solo", data=T0))
        self.assertEqual(self.frasi(), ["1x01"])

    def test_scadenza_titolo_corrente(self):
        bot = Bot(self.archivio, self._invia, scadenza_titolo_secondi=3600)
        bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        bot.gestisci_update(msg_video(caption="1x01", unique="s1",
                                      data=T0 + 60, thread=7))
        # Oltre la scadenza dall'ultimo episodio: niente eredità.
        bot.gestisci_update(msg_video(caption="1x02", unique="s2",
                                      data=T0 + 60 + 3601, thread=7))
        self.assertEqual(self.frasi(), [f"{TITOLO_ICEBLADE} 1x01", "1x02"])

    def test_formati_audit_tappeto_2026_12_16(self):
        # Formati veri trovati nell'audit di tutti i titoli.
        casi = {
            "06x11 - Vikings": ("Vikings", 6, 11),
            "Van Helsing.5x01": ("Van Helsing", 5, 1),
            "24 1x15": ("24", 1, 15),
            "11.22.63 1x04 ITA": ("11.22.63", 1, 4),
            "SLASHER 1x03: Come il fuoco": ("SLASHER", 1, 3),
            "Gli Snorky 1x02b alieni": ("Gli Snorky", 1, 2),
            "The Seven Deadly Sins -1×14 titolo":
                ("The Seven Deadly Sins", 1, 14),
            "L’INCREDIBILE HULK-2 STAGIONE EP-3":
                ("L’INCREDIBILE HULK", 2, 3),
            "Gotham stagione 3 ep.21-22": ("Gotham", 3, 21),
            "Happy days (stagione 9)ep.11": ("Happy days", 9, 11),
            "Flor 1: Stagione 1 EP 4O": ("Flor 1", 1, 40),
            "Kally's Mashup - S1: EP.29: Titolo": ("Kally's Mashup", 1, 29),
            "Shin Hakkenden Episodio 1x01Lacrime": ("Shin Hakkenden", 1, 1),
            "Le nuove avventure di kimba (episodio 1)":
                ("Le nuove avventure di kimba", 0, 1),
            "Cilek Kokusu 5 Episodio Sub Ita": ("Cilek Kokusu", 0, 5),
            "devilman 1 puntata": ("devilman", 0, 1),
        }
        for titolo, atteso in casi.items():
            analisi = analizza_episodio(titolo)
            self.assertIsNotNone(analisi, titolo)
            self.assertEqual(analisi[:3], atteso, titolo)
        # Etichette nude (serie dalla scheda): emoji, doppi, generiche.
        self.assertEqual(etichetta_episodio("🤖S2 E1 — TITOLO🤖"),
                         "2x01 TITOLO")
        self.assertEqual(etichetta_episodio("🤖S1 E37 & 38 — A & B🤖"),
                         "1x37 A & B")
        self.assertEqual(etichetta_episodio("Stagione 3 ep.2- Titolo"),
                         "Stagione 3 Episodio 2 Titolo")
        self.assertEqual(etichetta_episodio("Episodio 2 S2 (Episodio 26)"),
                         "Stagione 2 Episodio 2")
        self.assertEqual(etichetta_episodio("Puntata ep 9"), "Episodio 9")
        self.assertEqual(
            etichetta_episodio("✅ Stagione 2 Stagione 2 ep.1"),
            "Stagione 2 Episodio 1")

    def test_formati_episodio_e_caption_vera(self):
        for caption in ("1x01", "Ep. 3", "Episodio 3",
                        "puntata 3", "03"):
            self.assertEqual(etichetta_episodio(caption), caption)
        # Formati S/E normalizzati, serie dalla scheda precedente.
        self.assertEqual(etichetta_episodio("¹07"), "107")
        self.assertEqual(etichetta_episodio("09³"), "093")
        self.assertEqual(etichetta_episodio("S01E02"), "1x02")
        self.assertEqual(etichetta_episodio("S01 E08"), "1x08")
        self.assertEqual(
            etichetta_episodio("⭐️S4 E5 — PREVEDERE IL FUTURO⭐️"),
            "4x05 PREVEDERE IL FUTURO")
        self.assertEqual(etichetta_episodio("S05E10 inglese"),
                         "5x10 inglese")
        # Nome serie generico: etichetta nuda, serie dalla scheda.
        self.assertEqual(
            etichetta_episodio("⭐️STAGIONE 5⭐️ 5x18 UNA ROSA SENZA SPINE"),
            "5x18 UNA ROSA SENZA SPINE")
        self.assertEqual(etichetta_episodio("Serie 3 ep 12 1"),
                         "Stagione 3 Episodio 12 1")
        self.assertEqual(etichetta_episodio("Episodio 1x2"), "1x02")
        self.assertEqual(etichetta_episodio("STAGIONE 2 SUB ITA Ep.1"),
                         "Stagione 2 Episodio 1")
        from bot import nome_serie_canonico
        self.assertIsNone(nome_serie_canonico("STAGIONE 2 SUB ITA", 0))
        self.assertIsNone(nome_serie_canonico("STAGIONE 5", 5))
        # Formati scoperti in discovery: -EP- N, Serie-N, N.Serie.
        self.assertEqual(analizza_episodio("GATCHAMAN -EP- 32 Le spore")[:3],
                         ("GATCHAMAN", 0, 32))
        self.assertEqual(analizza_episodio("GOLDRAKE-71 – Il destino")[:3],
                         ("GOLDRAKE", 0, 71))
        self.assertEqual(analizza_episodio("02.Robotech")[:3],
                         ("Robotech", 0, 2))
        self.assertEqual(etichetta_episodio("07 - Robottino al circo"),
                         "Episodio 7 Robottino al circo")
        # Hashtag: etichetta nuda, serie dalla scheda; con nome serie
        # dopo il trattino la riconosce analizza_episodio.
        self.assertEqual(etichetta_episodio("#Ep1 #S1 #SubIta"), "1x01")
        self.assertEqual(etichetta_episodio("#Ep12 #ITA - Fine"),
                         "Episodio 12")
        self.assertEqual(
            analizza_episodio("#Ep6 #S1 #ITA - Duel Monsters"),
            ("Duel Monsters", 1, 6, "1x06"))
        self.assertEqual(
            analizza_episodio("Blue dragon ep 35Le rovine")[0],
            "Blue dragon")
        self.assertEqual(
            analizza_episodio("Serie - Titolo...S01E15")[:3],
            ("Serie - Titolo", 1, 15))
        for caption in ("Blue Cave (2024)", ""):
            self.assertEqual(etichetta_episodio(caption), "")
        # "1x01 titolo" e "5 x 13 titolo": etichetta + titolo episodio,
        # la serie la dà la scheda precedente.
        self.assertEqual(etichetta_episodio("1x01 il risveglio"),
                         "1x01 il risveglio")
        self.assertEqual(etichetta_episodio("5 x 13 il diamante"),
                         "5x13 il diamante")
        # Caption vera lunga vince e aggiorna il titolo corrente.
        self.bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="Altra Serie (2025) SUB ITA", unique="vera",
            data=T0 + 60, thread=7))
        self.bot.gestisci_update(msg_video(caption="2x01", unique="vera2",
                                           data=T0 + 120, thread=7))
        self.assertEqual(self.frasi(), ["Altra Serie (2025) SUB ITA",
                                        "Altra Serie (2025) SUB ITA 2x01"])

    def test_pacchetti_episodi(self):
        for caption in ("Episodi 6, 7, 8 e 9", "Episodi da 1 a 16",
                        "Episodi dal 28 a 43", "Episodio 3,4,5 e 6",
                        "7,8,9 e 10", "Episodi 49,50,51 e 52 (FINE)"):
            self.assertEqual(etichetta_episodio(caption), caption)
        # Serie con episodi singoli titolati, poi pacchetti senza nome:
        # ereditano la serie (senza il numero dell'ultimo episodio).
        for i in range(1, 6):
            self.bot.gestisci_update(msg_video(
                caption=f"Re dei Mech {i}", unique=f"mech{i}",
                data=T0 + i, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="Episodi 6, 7, 8 e 9", unique="mech6",
            data=T0 + 10, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="Episodi 49,50,51 e 52 (FINE)", unique="mech49",
            data=T0 + 11, thread=7))
        self.assertEqual(self.frasi()[-2:],
                         ["Re dei Mech Episodi 6, 7, 8 e 9",
                          "Re dei Mech Episodi 49,50,51 e 52 (FINE)"])
        nomi = {g["nome"]: len(g["episodi"])
                for g in self.archivio.gruppi_serie()}
        self.assertEqual(nomi.get("Re dei Mech"), 7)

    def test_titoli_solo_numero_ereditano_serie(self):
        for caption in ("23 e 24", "1 e 2 puntata", "8.", "17,5", "7.5"):
            self.assertEqual(etichetta_episodio(caption), caption)
        # Superdog: pacchetto "23 e 24" poi numeri nudi.
        self.bot.gestisci_update(msg_video(
            caption="Superdog Black (1977) Stagione 1 22", unique="sd22",
            data=T0, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="23 e 24", unique="sd23", data=T0 + 1, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="25", unique="sd25", data=T0 + 2, thread=7))
        # Suits: "8." poi "9. Titolo" senza inquinare il titolo corrente.
        self.bot.gestisci_update(msg_video(
            caption="Suits (2018) Stagione 7 7. Completa rivelazione",
            unique="su7", data=T0 + 3, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="8.", unique="su8", data=T0 + 4, thread=7))
        self.bot.gestisci_update(msg_video(
            caption="9. Vergogna", unique="su9", data=T0 + 5, thread=7))
        self.assertEqual(self.frasi(), [
            "Superdog Black (1977) Stagione 1 22",
            "Superdog Black (1977) Stagione 1 23 e 24",
            "Superdog Black (1977) Stagione 1 25",
            "Suits (2018) Stagione 7 7. Completa rivelazione",
            "Suits (2018) Stagione 7 8.",
            "Suits (2018) Stagione 7 9. Vergogna",
        ])

    def test_reinoltro_corregge_serie_sbagliata(self):
        # Titolo inquinato da un'eredità sbagliata, poi reinoltro con
        # scheda giusta: stessa coda numerica, serie corretta vince.
        self.archivio.salva_video(
            file_id="f1", file_unique_id="sd23",
            descrizione="Altra Serie 23 e 24", gruppo_id=GRUPPO,
            message_id=1, media_group_id=None, data=T0, frase_pronta=True)
        self.archivio.salva_video(
            file_id="f1", file_unique_id="sd23",
            descrizione="Superdog Black (1977) Stagione 1 23 e 24",
            gruppo_id=GRUPPO, message_id=1, media_group_id=None,
            data=T0 + 1, frase_pronta=True)
        self.assertEqual(self.frasi(),
                         ["Superdog Black (1977) Stagione 1 23 e 24"])
        for unico, vecchio, nuovo in (
                ("sd25", "23 e 24 25",
                 "Superdog Black (1977) Stagione 1 25"),
                ("su9", "8. 9. Vergogna",
                 "Suits (2018) Stagione 7 9. Vergogna"),
                ("sl19", "17,5 19",
                 "Slime (2021) Stagione 3 19")):
            self.archivio.salva_video(
                file_id="f", file_unique_id=unico, descrizione=vecchio,
                gruppo_id=GRUPPO, message_id=2, media_group_id=None,
                data=T0, frase_pronta=True)
            self.archivio.salva_video(
                file_id="f", file_unique_id=unico, descrizione=nuovo,
                gruppo_id=GRUPPO, message_id=2, media_group_id=None,
                data=T0 + 1, frase_pronta=True)
            self.assertIn(nuovo, self.frasi())
        self.assertEqual(etichetta_episodio("9. Vergogna"),
                         "9. Vergogna")

    def test_titolo_corrente_persistito(self):
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "stato.json"
            archivio = Archivio(percorso)
            bot = Bot(archivio, self._invia)
            bot.gestisci_update(msg_foto(caption=CAPTION_ICEBLADE, data=T0, thread=7))
            bot.gestisci_update(msg_video(caption="1x01", unique="p1",
                                          data=T0 + 60, thread=7))
            archivio.salva()
            # Nuova sessione: l'episodio successivo eredita ancora.
            ricaricato = Archivio(percorso)
            bot2 = Bot(ricaricato, self._invia)
            bot2.gestisci_update(msg_video(caption="1x02", unique="p2",
                                           data=T0 + 600, thread=7))
            frasi = [r["prima_frase"] for r in
                     sorted(ricaricato.video, key=lambda r: r["id"])]
            self.assertEqual(frasi, [f"{TITOLO_ICEBLADE} 1x01",
                                     f"{TITOLO_ICEBLADE} 1x02"])
            self.assertNotIn("TRAMA", percorso.read_text(encoding="utf-8"))


class TestCartelle(Base):
    def topic(self, thread, nome, data=T0):
        return {"message": {
            "message_id": 1, "date": data, "message_thread_id": thread,
            "chat": {"id": GRUPPO, "type": "supergroup"},
            "from": {"id": UTENTE},
            "forum_topic_created": {"name": nome, "icon_color": 1},
        }}

    def privato(self, testo):
        self.bot.gestisci_update(msg_testo(
            testo, chat_id=UTENTE, tipo="private", data=T0 + 100))

    def test_topic_nome_da_servizio_e_cartella(self):
        self.bot.gestisci_update(self.topic(10, "Serie tv"))
        self.bot.gestisci_update(msg_video(caption="Full Monty 1x8.",
                                           unique="s1", thread=10, data=T0 + 5))
        self.bot.gestisci_update(self.topic(20, "Film natalizi"))
        self.bot.gestisci_update(msg_video(caption="Il Grinch (2018).",
                                           unique="n1", thread=20, data=T0 + 6))
        self.assertEqual(self.archivio.cartelle(),
                         [("Film natalizi", 1), ("Serie tv", 1)])
        self.assertEqual(
            self.archivio.per_cartella("Serie tv")[0]["prima_frase"],
            "Full Monty 1x8.")
        self.assertEqual(self.chiamate, [])  # invisibile nel gruppo

    def test_cartella_link_vari_gruppi_nascosta(self):
        self.bot.gestisci_update(self.topic(40, "Link vari gruppi"))
        self.bot.gestisci_update(msg_video(caption="Annuncio canale.",
                                           unique="l1", thread=40, data=T0))
        self.assertEqual(self.archivio.cartelle(), [])

    def test_topic_sconosciuto_provvisorio_poi_nome(self):
        self.bot.gestisci_update(msg_video(caption="Film horror.",
                                           unique="h1", thread=30, data=T0))
        self.assertEqual(self.archivio.cartelle(), [("Topic 30", 1)])
        self.bot.gestisci_update(self.topic(30, "Film Horror", data=T0 + 10))
        self.assertEqual(self.archivio.cartelle(), [("Film Horror", 1)])

    def test_senza_thread_e_vecchi_record_senza_cartella(self):
        # Senza topic = vecchio Archivio storico: niente più cartella
        # "Senza cartella", i film singoli vanno in Film.
        self.bot.gestisci_update(msg_video(caption="Senza topic.", unique="x1"))
        self.archivio.video.append({
            "id": 99, "file_id": "f", "file_unique_id": "vecchio",
            "prima_frase": "Vecchio film", "gruppo_id": GRUPPO,
            "message_id": 1, "media_group_id": None, "data": T0})
        self.assertEqual(self.archivio.cartelle(), [("Film", 2)])

    def test_marcatore_import_privato(self):
        self.privato("#cartella Anime sub ita")
        self.assertIn("Anime sub ita", self.ultimo_testo())
        self.bot.gestisci_update(msg_foto(
            caption=CAPTION_ICEBLADE, chat_id=UTENTE, tipo="private", data=T0))
        self.bot.gestisci_update(msg_video(
            caption="1x01", chat_id=UTENTE, tipo="private",
            unique="imp-ep", data=T0 + 5))
        riga = self.archivio.ultimi()[0]
        self.assertEqual(riga["categoria"], "Anime sub ita")
        self.assertEqual(riga["prima_frase"], f"{TITOLO_ICEBLADE} 1x01")
        # Cambio marcatore: i prossimi import cambiano cartella.
        self.privato("#cartella Cartoni")
        self.bot.gestisci_update(msg_video(
            caption="Il Grinch (2018).", chat_id=UTENTE, tipo="private",
            unique="imp-grinch", data=T0 + 10))
        self.assertEqual(self.archivio.ultimi()[0]["categoria"], "Cartoni")

    def test_comando_cartelle_e_callback(self):
        self.bot.gestisci_update(self.topic(10, "Serie tv"))
        self.bot.gestisci_update(msg_video(caption="Serie A.", unique="a",
                                           thread=10, data=T0 + 1))
        self.bot.gestisci_update(msg_video(caption="Serie B.", unique="b",
                                           thread=10, data=T0 + 2))
        self.chiamate.clear()
        self.privato("/cartelle")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        pulsanti = messaggio["reply_markup"]["inline_keyboard"]
        self.assertEqual(pulsanti[0][0]["text"], "📁 Serie tv (2)")
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-cart", "from": {"id": UTENTE},
            "data": pulsanti[0][0]["callback_data"],
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        self.assertIn("Serie tv", messaggio["text"])
        # 2 titoli + tasto Indietro verso le cartelle.
        pulsanti = messaggio["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(pulsanti), 3)
        self.assertEqual(pulsanti[-1][0]["text"], "⬅️ Indietro")
        self.assertEqual(pulsanti[-1][0]["callback_data"], "menu:cartelle")

    def test_cartella_sfoglia_pagine_avanti_indietro(self):
        self.bot.gestisci_update(self.topic(10, "Film"))
        for i in range(25):
            self.bot.gestisci_update(msg_video(
                caption=f"Film numero {i} (2020).", unique=f"f{i}",
                thread=10, data=T0 + i))
        cartella_id = self.archivio.id_cartella("Film")
        def apri(pagina):
            self.chiamate.clear()
            self.bot.gestisci_update({"callback_query": {
                "id": f"cb-p{pagina}", "from": {"id": UTENTE},
                "data": f"cartella:{cartella_id}:{pagina}",
                "message": {"chat": {"id": UTENTE, "type": "private"}},
            }})
            messaggio = [p for m, p in self.chiamate
                         if m == "sendMessage"][0]
            return [b for riga in messaggio["reply_markup"]
                    ["inline_keyboard"] for b in riga]
        pulsanti = apri(0)
        testi = [b["text"] for b in pulsanti]
        self.assertIn("Avanti ▶️", testi)
        self.assertIn("Pagina 1/3", testi)
        self.assertNotIn("◀️ Indietro", testi)
        # Film aperto da pagina 2: Indietro torna a pagina 2.
        pulsanti = apri(1)
        primo = next(b for b in pulsanti
                     if b["callback_data"].startswith("video:"))
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-film", "from": {"id": UTENTE},
            "data": primo["callback_data"],
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        video = [p for m, p in self.chiamate if m == "sendVideo"][0]
        indietro = video["reply_markup"]["inline_keyboard"][-1][0]
        self.assertEqual(indietro["callback_data"],
                         f"cartella:{cartella_id}:1")
        pulsanti = apri(2)
        testi = [b["text"] for b in pulsanti]
        self.assertIn("Pagina 3/3", testi)
        self.assertIn("◀️ Indietro", testi)
        self.assertNotIn("Avanti ▶️", testi)
        self.assertEqual(testi[-1], "⬅️ Indietro")

    def test_indietro_episodio_archivio_storico_torna_alla_serie(self):
        # Episodi senza topic (vecchio Archivio storico): Indietro dal video
        # deve tornare alla cartella serie, non alla home.
        for i in range(1, 5):
            self.bot.gestisci_update(msg_video(
                caption=f"Steven Universe (2013) 5x{i:02d} titolo {i}",
                unique=f"su{i}", data=T0 + i))
        riga = self.archivio.video[0]
        indietro = self.bot._pulsante_indietro(riga)
        self.assertTrue(indietro["callback_data"].startswith("serie:"),
                        indietro)
        self.assertNotEqual(indietro["callback_data"], "menu:home")
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-ep", "from": {"id": UTENTE},
            "data": f"video:{riga['id']}",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        video = [p for m, p in self.chiamate if m == "sendVideo"][0]
        indietro = video["reply_markup"]["inline_keyboard"][-1][0]
        self.assertTrue(indietro["callback_data"].startswith("serie:"),
                        indietro)

    def test_preferiti_aggiungi_lista_rimuovi(self):
        self.bot.gestisci_update(self.topic(10, "Film"))
        self.bot.gestisci_update(msg_video(caption="Dune (2021).",
                                           unique="d1", thread=10, data=T0))
        self.chiamate.clear()
        self.privato("/cerca dune")
        video = [p for m, p in self.chiamate if m == "sendVideo"][0]
        testi = [b[0]["text"] for b in video["reply_markup"]["inline_keyboard"]]
        self.assertIn("⭐ Aggiungi ai preferiti", testi)
        self.assertTrue(any(t.startswith("⬅️ Indietro") for t in testi))
        video_id = self.archivio.video[0]["id"]
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-pref", "from": {"id": UTENTE},
            "data": f"pref:{video_id}",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        self.assertTrue(self.archivio.nei_preferiti(UTENTE, video_id))
        self.chiamate.clear()
        self.privato("/preferiti")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        testi = [b[0]["text"] for b in messaggio["reply_markup"]["inline_keyboard"]]
        self.assertTrue(any("Dune" in t for t in testi))
        self.assertEqual(testi[-1], "⬅️ Indietro")
        # Secondo tocco: rimuove.
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-pref2", "from": {"id": UTENTE},
            "data": f"pref:{video_id}",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        self.assertFalse(self.archivio.nei_preferiti(UTENTE, video_id))

    def test_ricerca_mostra_cartella_e_filtro(self):
        self.bot.gestisci_update(self.topic(20, "Film natalizi"))
        self.bot.gestisci_update(msg_video(caption="Grinch a Natale.",
                                           unique="g1", thread=20, data=T0 + 1))
        self.bot.gestisci_update(msg_video(caption="Grinch horror.",
                                           unique="g2", thread=30, data=T0 + 2))
        self.chiamate.clear()
        self.privato("/cerca grinch")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        testi = [b[0]["text"] for b in messaggio["reply_markup"]["inline_keyboard"]]
        self.assertTrue(any("📁 Film natalizi" in t for t in testi))
        self.chiamate.clear()
        self.privato("/cerca Film natalizi: grinch")
        video = [p for m, p in self.chiamate if m == "sendVideo"]
        self.assertEqual(len(video), 1)
        self.assertEqual(video[0]["video"], "vid-g1")
        self.assertIn("📁 Film natalizi", video[0]["caption"])

    def test_cartelle_persistite(self):
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "stato.json"
            archivio = Archivio(percorso)
            bot = Bot(archivio, self._invia)
            bot.gestisci_update(self.topic(10, "Serie tv"))
            bot.gestisci_update(msg_video(caption="Serie A.", unique="p",
                                          thread=10, data=T0 + 1))
            archivio.salva()
            ricaricato = Archivio(percorso)
            self.assertEqual(ricaricato.cartelle(), [("Serie tv", 1)])
            self.assertEqual(ricaricato.nome_topic(GRUPPO, 10), "Serie tv")

class TestSerieStagioni(Base):
    def privato(self, testo):
        self.bot.gestisci_update(msg_testo(
            testo, chat_id=UTENTE, tipo="private", data=T0 + 100))

    def _scheda_chuck(self, stagione=None, data=T0):
        caption = "Chuck (2007)\n\n#azione\n\nTRAMA:\n\nUn nerd."
        if stagione:
            caption = f"Chuck (2007)\n\n#azione\n\nSTAGIONE {stagione}"
        self.bot.gestisci_update(msg_foto(caption=caption, data=data))

    def test_episodi_numerati_con_titolo(self):
        self._scheda_chuck()
        for i in (1, 2, 3):
            self.bot.gestisci_update(msg_video(
                caption=f"{i}. Chuck vs. episodio {i}", unique=f"c{i}",
                data=T0 + i))
        titoli = [r["prima_frase"] for r in self.archivio.video]
        self.assertEqual(titoli[0], "Chuck (2007) 1. Chuck vs. episodio 1")

    def test_cartelle_stagioni_da_ricerca(self):
        self._scheda_chuck()
        for i in (1, 2, 3):
            self.bot.gestisci_update(msg_video(
                caption=f"{i}. Chuck vs. episodio {i}", unique=f"c{i}",
                data=T0 + i))
        self._scheda_chuck(stagione=2, data=T0 + 10)
        for i in (1, 2, 3):
            self.bot.gestisci_update(msg_video(
                caption=f"{i}. Chuck vs. stagione due {i}", unique=f"d{i}",
                data=T0 + 10 + i))
        self.chiamate.clear()
        self.privato("/cerca chuck")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        pulsanti = messaggio["reply_markup"]["inline_keyboard"]
        testi = [b[0]["text"] for b in pulsanti]
        self.assertIn("📁 Chuck (2007) — Stagione 1 (3 episodi)", testi)
        self.assertIn("📁 Chuck (2007) — Stagione 2 (3 episodi)", testi)
        # Tocco la cartella stagione 1: escono gli episodi in ordine.
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-serie", "from": {"id": UTENTE},
            "data": pulsanti[0][0]["callback_data"],
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        testi = [b[0]["text"] for b in messaggio["reply_markup"]["inline_keyboard"]]
        self.assertEqual(testi, ["▶️ 1. Chuck vs. episodio 1",
                                 "2. Chuck vs. episodio 2",
                                 "3. Chuck vs. episodio 3",
                                 "⬅️ Indietro"])

    def test_serie_1x04_raggruppata(self):
        for i in (1, 2, 3, 4):
            self.bot.gestisci_update(msg_video(
                caption=f"After Life 1x0{i}", unique=f"a{i}", data=T0 + i))
        gruppi = self.archivio.gruppi_serie()
        self.assertEqual(len(gruppi), 1)
        self.assertEqual(gruppi[0]["nome"], "After Life — Stagione 1")
        self.assertEqual(len(gruppi[0]["episodi"]), 4)

    def test_reinoltro_aggiorna_titolo_povero(self):
        self.bot.gestisci_update(msg_video(caption="1.", unique="x1", data=T0))
        self.assertEqual(self.archivio.video[0]["prima_frase"], "1.")
        self._scheda_chuck(data=T0 + 5)
        self.bot.gestisci_update(msg_video(
            caption="1. Chuck vs. i servizi segreti", unique="x1",
            data=T0 + 6))
        self.assertEqual(len(self.archivio.video), 1)
        self.assertEqual(self.archivio.video[0]["prima_frase"],
                         "Chuck (2007) 1. Chuck vs. i servizi segreti")

    def test_marcatore_topic_rinomina_cartella(self):
        self.bot.gestisci_update(msg_video(caption="Film horror uno.",
                                           unique="h1", thread=167135,
                                           data=T0))
        self.assertEqual(self.archivio.cartelle(), [("Topic 167135", 1)])
        self.privato(f"#topic {GRUPPO} 167135 Film Horror")
        self.assertEqual(self.archivio.cartelle(), [("Film Horror", 1)])

    def test_episodi_visti_e_continua(self):
        self._scheda_chuck()
        for i in (1, 2, 3):
            self.bot.gestisci_update(msg_video(
                caption=f"{i}. Chuck vs. episodio {i}", unique=f"c{i}",
                data=T0 + i))
        # Apro il primo episodio dal pulsante: diventa visto.
        primo = self.archivio.video[0]
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-v", "from": {"id": UTENTE},
            "data": f"video:{primo['id']}",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        self.assertTrue(self.archivio.ha_visto(UTENTE, primo["id"]))
        # /continua propone il secondo episodio.
        self.chiamate.clear()
        self.privato("/continua")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        pulsante = messaggio["reply_markup"]["inline_keyboard"][0][0]
        self.assertIn("2. Chuck vs. episodio 2", pulsante["text"])
        self.assertIn("(1/3)", pulsante["text"])
        # Correggo: non visto.
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-nv", "from": {"id": UTENTE},
            "data": f"nonvisto:{primo['id']}",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        self.assertFalse(self.archivio.ha_visto(UTENTE, primo["id"]))

    def test_episodio_due_righe_con_scheda(self):
        self.bot.gestisci_update(msg_foto(
            caption="Supergirl (2016)\n\n#sci-fi\n\nTRAMA:\n\nKara."))
        self.bot.gestisci_update(msg_video(
            caption="EPISODIO 1\nVia, più veloce della luce!",
            unique="sg1", data=T0 + 1))
        self.assertEqual(
            self.archivio.video[0]["prima_frase"],
            "Supergirl (2016) EPISODIO 1 Via, più veloce della luce!")

    def test_gruppi_lesson_e_numero_finale(self):
        for i in range(44):
            self.bot.gestisci_update(msg_video(
                caption=f"GTO - Great Teacher Onizuka Lesson {i:02d}",
                unique=f"gto{i}", data=T0 + i))
        for i in range(1, 8):
            self.bot.gestisci_update(msg_video(
                caption=f"LA SIGNORA IN ROSA {i}", unique=f"rosa{i}",
                data=T0 + 100 + i))
        nomi = {g["nome"]: len(g["episodi"])
                for g in self.archivio.gruppi_serie()}
        self.assertEqual(nomi.get("GTO - Great Teacher Onizuka"), 44)
        self.assertEqual(nomi.get("LA SIGNORA IN ROSA"), 7)

    def test_ultimi_titoli_raggruppano_serie(self):
        for i in range(1, 25):
            self.bot.gestisci_update(msg_video(
                caption=f"Chrono Crusade {i}", unique=f"cc{i}",
                data=T0 + i))
        self.bot.gestisci_update(msg_video(
            caption="Un film singolo", unique="film1", data=T0 + 100))
        self.chiamate.clear()
        self.privato("/ultimi")
        messaggio = [p for m, p in self.chiamate if m == "sendMessage"][0]
        testi = [r[0]["text"] for r in messaggio["reply_markup"]["inline_keyboard"]]
        self.assertEqual(len(testi), 2)
        self.assertIn("Chrono Crusade (24 episodi)", testi[1])

    def test_nome_serie_canonico(self):
        from bot import nome_serie_canonico
        self.assertIsNone(nome_serie_canonico("Stagione 1", 0))
        self.assertIsNone(nome_serie_canonico("EPISODIO", 0))
        self.assertEqual(nome_serie_canonico("PJ Masks (2016) Stagione 1", 1),
                         ("PJ Masks (2016)", 1))
        self.assertEqual(
            nome_serie_canonico("KEN ILGUERRIERO - HOKUTO NO KEN", 1),
            ("Ken Il Guerriero", 1))

class TestRiclassificazioneStorico(Base):
    """Vecchi record senza topic: niente Archivio storico."""

    def storico(self, titolo, unique, categoria=None, info=None):
        self.archivio.salva_video(
            file_id="vid-" + unique, file_unique_id=unique,
            descrizione=titolo, frase_pronta=True, gruppo_id=GRUPPO,
            message_id=1, media_group_id=None, data=T0,
            categoria=categoria, info=info)
        return self.archivio.video[-1]

    def test_classificazione_base(self):
        casi = [
            ("I Puffi 1x01", "Cartoni"),
            ("Lupin III 1x01", "Anime ita"),
            ("Vampire Knight stagione 1 Ep.1", "Anime ita"),
            ("Dr. House 1x01", "Serie tv"),
            ("Titanic (1997)", "Film"),
            ("Black Clover 1x01 SUB ITA", "Anime sub ita"),
            ("Alta infedeltà ep.1", "Reality documentari ❤️"),
            ("Intervista a Verissimo Puntata 10", "Reality documentari ❤️"),
            ("Soy Luna 1x01", "Serie tv"),
            ("Flor 42", "Serie tv"),
            ("La Signora in Rosa 3", "Serie tv"),
            ("Sword Art Online: The Movie (2017)", "Anime ita"),
            ("Leroy e Stitch (2006)", "Cartoni"),
            ("GATCHAMAN-SIGLA INIZIALE", "Film"),
            ("Devilman OAV 01", "Film"),
            ("Scary Movie 2", "Film"),
            ("Sharknado 3", "Film"),
            ("Gordian 15", "Anime ita"),
            ("Ep.", "Da sistemare"),
            ("Sigla", "Da sistemare"),
            ("Film", "Da sistemare"),
            ("¹07 108", "Da sistemare"),
            # Serie dal vivo sottotitolata: non è un anime.
            ("Vita da Strega 1x01 SUB ITA", "Serie tv"),
            ("Robin Hood 1x01", "Serie tv"),
            ("Batman (1989)", "Film"),
            ("Batman TAS 1x01", "Cartoni"),
        ]
        for i, (titolo, atteso) in enumerate(casi):
            riga = self.storico(titolo, f"st{i}")
            self.assertEqual(self.archivio.categoria_video(riga), atteso,
                             titolo)
            self.assertEqual(cartella_storico(riga), atteso, titolo)

    def test_topic_vero_non_toccato_e_dedicate_intatte(self):
        # Chi ha un topic vero resta dov'è, anche se il titolo
        # farebbe pensare a un'altra cartella.
        riga = self.storico("I Puffi 1x01", "tp1", categoria="Serie tv")
        self.assertEqual(self.archivio.categoria_video(riga), "Serie tv")
        riga = self.storico("Dr. House 1x01", "tp2", categoria="I SIMPSON")
        self.assertEqual(self.archivio.categoria_video(riga), "I SIMPSON")
        riga = self.storico("Film horror uno", "tp3",
                            categoria="Film Horror")
        self.assertEqual(self.archivio.categoria_video(riga), "Film Horror")

    def test_cartelle_senza_archivio_storico(self):
        self.storico("I Puffi 1x01", "c1")
        self.storico("Titanic (1997)", "c2")
        self.storico("Ep.", "c3")
        nomi = dict(self.archivio.cartelle())
        self.assertNotIn("Senza cartella", nomi)
        self.assertEqual(nomi, {"Cartoni": 1, "Film": 1,
                                "Da sistemare": 1})
        self.chiamate.clear()
        self.bot.gestisci_update(msg_testo(
            "/cartelle", chat_id=UTENTE, tipo="private", data=T0 + 100))
        messaggio = [p for m, p in self.chiamate
                     if m == "sendMessage"][0]
        testi = [b[0]["text"] for b in
                 messaggio["reply_markup"]["inline_keyboard"]]
        self.assertFalse(any("Archivio storico" in t for t in testi))
        self.assertTrue(any("Da sistemare" in t for t in testi))

    def test_vecchio_pulsante_archivio_storico(self):
        self.storico("Titanic (1997)", "v1")
        self.chiamate.clear()
        self.bot.gestisci_update({"callback_query": {
            "id": "cb-vecchio", "from": {"id": UTENTE},
            "data": "cartella:0:2",
            "message": {"chat": {"id": UTENTE, "type": "private"}},
        }})
        messaggio = [p for m, p in self.chiamate
                     if m == "sendMessage"][0]
        self.assertIn("cartelle", messaggio["text"].lower())
        indietro = self.bot._pulsante_indietro(origine=(0, 2))
        self.assertEqual(indietro["callback_data"], "menu:cartelle")

    def test_reinoltro_con_topic_aggiorna_categoria_registrata(self):
        # La riclassificazione è solo di visualizzazione: se lo stesso
        # video viene reinoltrato con un topic vero, la categoria
        # salvata si aggiorna come prima.
        riga = self.storico("Titanic (1997)", "r1")
        self.assertEqual(self.archivio.categoria_video(riga), "Film")
        self.archivio.salva_video(
            file_id="vid-r1", file_unique_id="r1",
            descrizione="Titanic (1997)", frase_pronta=True,
            gruppo_id=GRUPPO, message_id=2, media_group_id=None,
            data=T0 + 1, categoria="Film Horror", thread_id=30)
        self.assertEqual(riga["categoria"], "Film Horror")
        self.assertEqual(self.archivio.categoria_video(riga),
                         "Film Horror")

    def test_correzioni_titoli_575_solo_in_memoria(self):
        # I 575 record dubbi risolti risalendo alla scheda nel gruppo:
        # titolo vero in memoria, cartella giusta, ma stato.json
        # conserva il titolo originale (correzione reversibile).
        casi = [
            ("AgADlAkAAt_x2FI", "Ep.",
             "Californication 1x01 Sesso e letteratura", "Serie tv"),
            ("AgADYA8AAqh22FM", "ST 2 EP 1 - La Fenice D'ombra",
             "Winx Club 2x01 - La Fenice D'ombra", "Cartoni"),
            ("AgADLwwAAu8b8VA", "Sigla",
             "Il Mio Amico Patrasche - Sigla", "Film"),
            ("AgADfgwAAl_rOVM", "Puntata ep 28 Puntata 29",
             "Love Is in the Air Episodio 29", "Serie tv"),
            ("AgADhgcAAqHrUFM", "¹07",
             "La Signora in Rosa Episodio 107", "Serie tv"),
        ]
        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "stato.json"
            video = [{
                "id": i + 1, "file_id": "vid", "file_unique_id": unique,
                "prima_frase": vecchio, "categoria": "Senza cartella",
                "thread_id": None, "gruppo_id": GRUPPO, "message_id": i,
                "media_group_id": None, "data": T0,
            } for i, (unique, vecchio, _, _) in enumerate(casi)]
            percorso.write_text(json.dumps(
                {"video": video, "prossimo_id": len(video) + 1}),
                encoding="utf-8")
            archivio = Archivio(percorso)
            for riga, (_, _, atteso, cartella_attesa) in zip(
                    archivio.video, casi):
                self.assertEqual(riga["prima_frase"], atteso)
                self.assertEqual(archivio.categoria_video(riga),
                                 cartella_attesa, atteso)
            # Ricerca e gruppi serie vedono il titolo corretto.
            self.assertEqual(
                len(archivio.cerca("californication")), 1)
            nomi_serie = {g["serie"] for g in archivio.gruppi_serie()}
            self.assertIn("Winx Club", nomi_serie)
            # Salvataggio: su disco torna il titolo originale.
            archivio._segna()
            archivio.salva()
            salvati = json.loads(
                percorso.read_text(encoding="utf-8"))["video"]
            self.assertEqual(
                [r["prima_frase"] for r in salvati],
                [vecchio for _, vecchio, _, _ in casi])
            # E in memoria resta il titolo corretto.
            self.assertEqual(archivio.video[0]["prima_frase"], casi[0][2])

    def test_nomi_animati_aggiunti_coi_575(self):
        for titolo, atteso in [
                ("Supa Strikas Stagione 4 Episodio 1, 2 e 3", "Cartoni"),
                ("Hulk e gli Agenti S.M.A.S.H. 1x01", "Cartoni"),
                ("Given - Film", "Anime ita")]:
            riga = self.storico(titolo, "n" + titolo[:4])
            self.assertEqual(self.archivio.categoria_video(riga), atteso,
                             titolo)

    def test_filtro_ricerca_per_cartella_riclassificata(self):
        self.storico("Lupin III 1x01", "f1")
        self.storico("Titanic (1997)", "f2")
        risultati = self.archivio.cerca("lupin", categoria="Anime ita")
        self.assertEqual(len(risultati), 1)
        self.assertEqual(
            self.archivio.cerca("lupin", categoria="Film"), [])


if __name__ == "__main__":
    unittest.main()
