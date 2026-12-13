# CercaVideo — bot Telegram

Indicizza i video che arrivano in un gruppo Telegram associando a ciascuno la
**prima frase della descrizione**, poi li ritrova in chat privata cercando
parole della descrizione.

Come viene scelta la descrizione, in ordine:

1. La **caption/didascalia** del video, se c'è.
2. Negli **album** (più video insieme), la caption di uno degli elementi vale
   per tutti.
3. Altrimenti il **messaggio di testo immediatamente precedente** nel gruppo,
   ma solo se è dello **stesso mittente** e arrivato entro **10 minuti**
   (configurabile, vedi sotto). Questo evita di associare al video frasi a
   caso di altre persone o vecchie conversazioni.

Vengono indicizzati i **video** e i **documenti video** (mp4, mkv, ecc.);
le GIF/animazioni sono escluse. I doppioni (stesso video rimandato) non
vengono duplicati in archivio.

## Limite importante: niente storico

La Bot API di Telegram **non permette di leggere i messaggi passati** di un
gruppo. Il bot indicizza solo i video arrivati **dopo** che è stato aggiunto
al gruppo e avviato. Per i video vecchi c'è l'**import manuale**: inoltrali
al bot in chat privata (con la caption, oppure manda prima un messaggio di
testo con la descrizione e subito dopo il video) e verranno archiviati.

## Attivazione

### 1. Crea il bot con BotFather

Su Telegram apri **@BotFather**, manda `/newbot`, scegli nome e username.
BotFather ti dà un **token**: tienilo segreto, non incollarlo in chat o nel
codice.

### 2. Disattiva la privacy mode (fondamentale)

Di default un bot in un gruppo vede solo comandi e messaggi che lo menzionano:
**non vedrebbe i video e le descrizioni**. Quindi, sempre con BotFather:

- `/setprivacy` → scegli il bot → **Disable**

In alternativa rendi il bot **amministratore del gruppo**: gli admin vedono
tutti i messaggi anche con privacy attiva. Se disattivi la privacy *dopo*
aver aggiunto il bot al gruppo, rimuovilo e riaggiungilo perché la modifica
abbia effetto.

### 3. Aggiungi il bot al gruppo

Aggiungi il bot al gruppo da indicizzare. Da quel momento (con il bot in
esecuzione) ogni nuovo video viene archiviato.

### 4. Configura e avvia

Variabili d'ambiente (mai token nel codice):

| Variabile | Obbligatoria | Significato |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | sì | Token dato da BotFather |
| `GRUPPI_CONSENTITI` | no | ID gruppi da indicizzare, separati da virgola (es. `-1001234567890`). Vuoto = tutti i gruppi in cui il bot è presente |
| `UTENTI_CONSENTITI` | no | ID utenti che possono cercare in privato, separati da virgola. Vuoto = chiunque scriva al bot. **Consigliato impostarlo** |
| `DB_PATH` | no | Percorso archivio SQLite (default `archivio.db` accanto a `bot.py`) |
| `FINESTRA_DESCRIZIONE_SECONDI` | no | Entro quanti secondi il messaggio precedente vale come descrizione (default `600`) |
| `RICHIEDI_STESSO_MITTENTE` | no | `1` (default): il messaggio precedente deve essere dello stesso mittente del video. `0`: vale di chiunque |

Avvio locale (Python 3, nessuna libreria da installare):

```bash
export TELEGRAM_BOT_TOKEN="il-token-di-botfather"
export UTENTI_CONSENTITI="il-tuo-id-telegram"
python3 bot.py
```

Per scoprire il tuo ID utente e l'ID del gruppo puoi usare bot come
@userinfobot, oppure leggere gli update grezzi; in alternativa lascia le
liste vuote all'inizio e restringile dopo.

## Uso

In chat privata col bot:

- `/cerca gatto tetto` — cerca video la cui descrizione contiene tutte le
  parole (accenti e maiuscole ignorati). Puoi anche scrivere direttamente
  le parole senza comando.
- Se c'è **un solo** risultato, il bot manda subito il video con la prima
  frase come caption. Se ce ne sono **più**, mostra una lista con pulsanti
  per scegliere. Se **nessuno**, lo dice chiaramente.
- `/ultimi` — ultimi 10 video indicizzati, con pulsanti.
- `/quanti` — numero di video in archivio.
- `/aiuto` — riepilogo comandi.
- Inoltra un video in privato per **importarlo** manualmente.

Il menu dei comandi viene registrato automaticamente all'avvio
(`setMyCommands`).

## Dove farlo girare

La ricerca deve rispondere subito, quindi il processo deve essere **sempre
attivo** (polling `getUpdates`):

- **Host sempre acceso** (consigliato): un piccolo VPS, un Raspberry Pi o un
  servizio tipo Railway/Fly.io. L'archivio SQLite resta sul disco della
  macchina: fai un backup periodico di `archivio.db`.
- **GitHub Actions a sessioni concatenate** (come gli altri tuoi bot):
  possibile, ma tra una sessione e l'altra ci sono buchi in cui il bot non
  risponde e — più grave — gli update Telegram scadono dopo circa 24 ore e
  i video arrivati a bot spento potrebbero non essere mai indicizzati.
  Inoltre l'archivio SQLite andrebbe salvato e ricommittato a ogni sessione.
  Per questo bot l'host sempre acceso è nettamente più affidabile.

Nota: il video non viene scaricato né copiato; in archivio c'è solo il
`file_id` Telegram, con cui il bot rimanda il video originale. Se il video
viene cancellato dal gruppo, Telegram potrebbe non farlo più inviare.

## Test

```bash
python3 -m unittest discover -s tests -v
```

Test offline con update finti e invio mockato: caption, messaggio
precedente (stesso/altro mittente, troppo vecchio), prima frase
(punteggiatura, a capo, link, emoji), album, deduplica, documenti video,
ricerca, pulsanti callback, import privato e permessi.
