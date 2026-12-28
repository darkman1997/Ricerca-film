# Ricerca film — bot Telegram (@Filmpertuttibot)

Indicizza i video che arrivano in un gruppo Telegram associando a ciascuno la
**prima frase della descrizione** (di solito il titolo), poi li ritrova in
chat privata cercando parole di quella prima frase. **La trama/descrizione
completa non viene salvata**: in archivio resta solo la prima frase, e la
ricerca guarda solo lì (una parola presente solo nella trama non trova
nulla).

Come viene scelta la descrizione, in ordine:

1. La **caption/didascalia** del video, se c'è.
2. Negli **album** (più video insieme), la caption di uno degli elementi vale
   per tutti.
3. Altrimenti il **messaggio immediatamente precedente** nel gruppo — testo
   oppure **caption di una foto/media** (la scheda film tipica: locandina
   con titolo, hashtag e trama, seguita dal video senza caption; la prima
   frase sarà il titolo, es. `Blue Cave (2024)`) — ma solo se è dello
   **stesso mittente** e arrivato entro **10 minuti** (configurabile, vedi
   sotto). Nei gruppi forum la descrizione precedente è ricordata **per
   topic**, così le schede non si incrociano tra topic diversi. Questo
   evita di associare al video frasi a caso di altre persone o vecchie
   conversazioni.

### Serie ed episodi (caso anime)

Se la caption del video è solo l'**etichetta dell'episodio** — `1x01`,
`S01E02`, `Ep. 3`, `Episodio 3`, `puntata 3` o un numero breve — il bot
la unisce al titolo della scheda precedente: scheda foto
`The Iceblade Sorcerer Shall Rule the World (2023) SUB ITA` + video
`1x01` viene salvato come
`The Iceblade Sorcerer Shall Rule the World (2023) SUB ITA 1x01`
(solo prima frase, niente trama). Gli episodi successivi (`1x02`,
`1x03`, …) **ereditano lo stesso titolo** anche senza una nuova scheda:
il titolo corrente è ricordato per chat, topic e mittente, con scadenza
di **60 minuti** rinnovata a ogni episodio (configurabile con
`TITOLO_CORRENTE_SECONDI`). Una nuova scheda o una caption vera lunga
sostituisce il titolo corrente. Cercando `iceblade` trovi tutti gli
episodi, con `iceblade 1x01` il singolo episodio. Un episodio senza
scheda precedente viene salvato con la sola etichetta.

Vengono indicizzati i **video** e i **documenti video** (mp4, mkv, ecc.);
le GIF/animazioni sono escluse. I doppioni (stesso video rimandato) non
vengono duplicati in archivio.

### Cartelle (topic del gruppo)

Ogni video sta nella sua **cartella**, cioè il topic del gruppo forum
dove è stato pubblicato (`Serie tv`, `Film natalizi`, `Film Horror`,
`Anime sub ita`, `Cartoni`…): il nome del topic viene catturato dai
messaggi di servizio del forum; finché il nome non è noto la cartella
si chiama provvisoriamente `Topic <id>` e si aggiorna da sola quando il
nome arriva. I video senza topic (quelli indicizzati prima dei topic,
il vecchio Archivio storico) vengono riclassificati al volo in
`Film`, `Serie tv`, `Cartoni`, `Anime ita`, `Anime sub ita` o
`Reality documentari ❤️` in base a titolo e nome serie (liste di
anime/cartoni/reality noti in `bot.py`, sigle e OVA trattati come
film, titoli generici senza nome in `Da sistemare`); lo stato non
viene riscritto e le cartelle dedicate (Simpson, Gundam, ecc.) non
vengono fuse né toccate. I 575 record dubbi rimasti (titoli generici
`Ep.`/`Sigla` ed episodi con nome gruppo strano tipo `ST 2 EP 1`)
sono stati risolti risalendo al messaggio originale nel gruppo e
salendo ai messaggi precedenti fino alla scheda col nome vero: la
mappa `_CORREZIONI_TITOLI_STORICO` in `bot.py` (chiave
`file_unique_id`) applica il titolo corretto solo in memoria, così
`Da sistemare` è vuota e lo stato conserva i titoli originali.

In privato: **`/cartelle`** elenca le cartelle con il numero di video e
pulsanti per sfogliare gli ultimi titoli di ciascuna; la ricerca resta
globale e mostra la cartella di ogni risultato, e si può limitare a una
cartella con **`/cerca Film natalizi: grinch`**.

Per l'import privato (vecchi film inoltrati a mano o dal lettore
cronologia) la cartella si indica con un messaggio marcatore prima dei
video: **`#cartella Serie tv`** — i video importati dopo vanno in quella
cartella finché non arriva un altro marcatore.

## Nel gruppo è invisibile

Nel gruppo il bot **non si vede e non si sente**: indicizza in silenzio,
non risponde a comandi, menzioni o testo, non manda messaggi di benvenuto
quando viene aggiunto e **non mostra il menu dei comandi** (`/start`,
`/cerca`, …) nella chat di gruppo. Il menu esiste **solo in chat privata**
(scope `all_private_chats`); all'avvio il bot cancella anche eventuali
menu registrati in precedenza per gli scope di default e di gruppo.

L'unica traccia inevitabile è il messaggio di sistema di Telegram
«X ha aggiunto @Filmpertuttibot» quando qualcuno lo aggiunge al gruppo:
lo genera Telegram, non il bot, e dipende dalle impostazioni del gruppo
(alcuni gruppi nascondono i messaggi di servizio). Il bot non può
impedirlo né cancellarlo da solo.

## Limite importante: niente storico

La Bot API di Telegram **non permette di leggere i messaggi passati** di un
gruppo. Il bot indicizza solo i video arrivati **dopo** che è stato aggiunto
al gruppo e avviato. Per i video vecchi c'è l'**import manuale**: inoltrali
al bot in chat privata (con la caption, oppure manda prima un messaggio di
testo con la descrizione e subito dopo il video) e verranno archiviati.

## Attivazione su GitHub Actions (consigliata)

Il bot gira a **sessioni concatenate** su GitHub Actions, come
l'antidoppioni: ogni sessione ascolta per circa 7 minuti
(`python bot.py --sessione 420`), salva l'archivio in `stato.json`
ricommittandolo nella repo e rilancia subito il giro successivo. Un cron
ogni 5 minuti fa da rete di sicurezza se la catena si interrompe.

Passi da fare una volta sola:

### 1. Aggiungi il token come secret

Su GitHub, nella repo **Ricerca-film**:
**Settings → Secrets and variables → Actions → New repository secret**

- Nome: `TELEGRAM_BOT_TOKEN`
- Valore: il token che BotFather ti ha dato per @Filmpertuttibot

Il token resta solo lì: non va nel codice e non va incollato in chat.
(Facoltativo: nella scheda **Variables** puoi aggiungere `UTENTI_CONSENTITI`
e `GRUPPI_CONSENTITI` con gli ID separati da virgola, per limitare chi può
cercare e quali gruppi indicizzare.)

### 2. Disattiva la privacy mode (fondamentale)

Di default un bot in un gruppo vede solo comandi e messaggi che lo
menzionano: **non vedrebbe i video e le descrizioni**. Su Telegram apri
**@BotFather**:

- `/setprivacy` → scegli @Filmpertuttibot → **Disable**

In alternativa rendi il bot **amministratore del gruppo**: gli admin vedono
tutti i messaggi anche con privacy attiva. Se disattivi la privacy *dopo*
aver aggiunto il bot al gruppo, rimuovilo e riaggiungilo perché la modifica
abbia effetto.

### 3. Aggiungi il bot al gruppo

Aggiungi **@Filmpertuttibot** al gruppo da indicizzare.

### 4. Avvia la prima sessione a mano

Su GitHub: **Actions → Ricerca film → Run workflow**. Da lì la catena si
mantiene da sola. Se una sessione fallisce (es. token sbagliato), il cron
riprova ogni 5 minuti: controlla i log in Actions.

### Limiti delle sessioni Actions

- Tra la fine di una sessione e l'inizio della successiva ci sono **piccole
  pause** (salvataggio stato + riavvio, di solito sotto il minuto): in quei
  momenti il bot non risponde, ma gli update Telegram **non si perdono** —
  vengono letti al giro dopo, perché l'offset è salvato in `stato.json`.
  La ricerca quindi può rispondere con un po' di ritardo, non è istantanea.
- Gli orari del cron GitHub **non sono garantiti**: se la catena si rompe,
  la ripartenza può tardare più dei 5 minuti previsti. Gli update scadono
  dopo circa 24 ore: un fermo più lungo farebbe perdere i video arrivati
  nel frattempo.
- L'archivio è `stato.json` nella repo (solo `file_id` e prima frase, niente trama e niente
  video): cresce piano e fa da backup automatico.

## Avvio locale (alternativa)

Variabili d'ambiente (mai token nel codice):

| Variabile | Obbligatoria | Significato |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | sì | Token dato da BotFather |
| `GRUPPI_CONSENTITI` | no | ID gruppi da indicizzare, separati da virgola (es. `-1001234567890`). Vuoto = tutti i gruppi in cui il bot è presente |
| `UTENTI_CONSENTITI` | no | ID utenti che possono cercare in privato, separati da virgola. Vuoto = chiunque scriva al bot. **Consigliato impostarlo** |
| `STATO_PATH` | no | Percorso archivio JSON (default `stato.json` accanto a `bot.py`) |
| `FINESTRA_DESCRIZIONE_SECONDI` | no | Entro quanti secondi il messaggio precedente vale come descrizione (default `600`) |
| `RICHIEDI_STESSO_MITTENTE` | no | `1` (default): il messaggio precedente deve essere dello stesso mittente del video. `0`: vale di chiunque |
| `TITOLO_CORRENTE_SECONDI` | no | Per quanti secondi il titolo della serie resta valido per gli episodi successivi, rinnovato a ogni episodio (default `3600`) |

```bash
export TELEGRAM_BOT_TOKEN="il-token-di-botfather"
export UTENTI_CONSENTITI="il-tuo-id-telegram"
python3 bot.py            # ascolto continuo
python3 bot.py --sessione 420   # una sessione da 7 minuti, poi esce
```

Per scoprire il tuo ID utente e l'ID del gruppo puoi usare bot come
@userinfobot; in alternativa lascia le liste vuote all'inizio e
restringile dopo.

## Uso

In chat privata col bot:

- `/cerca gatto tetto` — cerca video la cui prima frase salvata contiene
  tutte le parole (accenti e maiuscole ignorati). Puoi anche scrivere
  direttamente le parole senza comando.
- Se c'è **un solo** risultato, il bot manda subito il video con la prima
  frase come caption. Se ce ne sono **più**, mostra una lista con pulsanti
  per scegliere. Se **nessuno**, lo dice chiaramente.
- `/cartelle` — cartelle (topic) con conteggi e pulsanti per sfogliarle.
- `/cerca Film natalizi: grinch` — cerca solo in quella cartella.
- `/ultimi` — ultimi 10 video indicizzati, con pulsanti.
- `/quanti` — numero di video in archivio.
- `/aiuto` — riepilogo comandi.
- Inoltra un video in privato per **importarlo** manualmente.

Il menu dei comandi viene registrato automaticamente all'avvio
(`setMyCommands`), **solo per le chat private**: nel gruppo non compare.

## Dove farlo girare

- **GitHub Actions a sessioni concatenate** (impostazione attuale, vedi
  sopra): gratis, archivio salvato nella repo, piccole pause tra una
  sessione e l'altra.
- **Host sempre acceso** (VPS, Raspberry Pi, Railway/Fly.io): risposte
  istantanee, archivio `stato.json` sul disco della macchina (fai backup).
  Stesso codice, basta `python3 bot.py` senza `--sessione`.

Nota: il video non viene scaricato né copiato; in archivio c'è solo il
`file_id` Telegram, con cui il bot rimanda il video originale. Se il video
viene cancellato dal gruppo, Telegram potrebbe non farlo più inviare.

## Test

```bash
python3 -m unittest discover -s tests -v
```

Test offline con update finti e invio mockato: caption, messaggio
precedente e **foto con caption precedente** (scheda film, stesso/altro
mittente, troppo vecchia, topic forum separati), **episodi anime**
(scheda + `1x01`, sequenza `1x02`/`1x03`, nuova scheda, scadenza titolo),
prima frase
(punteggiatura, a capo, link, emoji), album, deduplica, documenti video,
ricerca, pulsanti callback, import privato, permessi, persistenza
JSON dello stato e sessione limitata.

## Cartelle serie e stagioni

Cercando una serie (es. `chuck`) gli episodi vengono raggruppati in
cartelle per stagione: `📁 Chuck (2007) — Stagione 1 (13 episodi)`.
Tocca la cartella per vedere gli episodi in ordine e ricevere quello
che vuoi. Funziona con i formati `1x04`, `S01E04`, `1. Titolo episodio`
e `Episodio 4`; la stagione si ricava dal formato o dalla scheda
("STAGIONE 2"). `/serie` elenca le serie più grandi in archivio.

## Episodi visti e /continua

Aprendo un episodio dal bot viene segnato come visto per quell'utente:
nella cartella della stagione i visti hanno ✅, il prossimo da vedere
▶️, e la cartella mostra il progresso ("visti 5"). Sotto il video un
pulsante permette di segnarlo di nuovo come non visto. `/continua`
elenca le serie iniziate col prossimo episodio da guardare.

## Menu, copertine e scheda film

`/start` mostra un menu con pulsanti (Cerca, Cartelle, Serie, Continua,
Ultimi, Film a caso). Dalla scheda foto che precede il video vengono
salvate locandina e trama breve (max 400 caratteri): sotto il video
compare "ℹ️ Scheda film" con copertina, titolo, cartella e trama.
Reinoltrare in privato una scheda foto aggancia locandina/trama ai
film già in archivio con quel titolo (recupero copertine).
