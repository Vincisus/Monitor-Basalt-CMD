<p align="center">
  <img src="docs/media/banner.svg" width="100%" alt="Monitor Basalt CMD: il monitor di Basalt dentro il terminale">
</p>

<p align="center">
  <a href="https://github.com/Vincisus/Monitor-Basalt-CMD/releases/latest"><img src="https://img.shields.io/github/v/release/Vincisus/Monitor-Basalt-CMD?label=ultima%20versione&color=FF7A3D&labelColor=090B0D&style=for-the-badge" alt="Ultima versione"></a>
  <img src="https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-090B0D?style=for-the-badge&labelColor=090B0D" alt="Windows, macOS e Linux">
  <img src="https://img.shields.io/badge/prezzo-gratis-090B0D?style=for-the-badge&labelColor=FF7A3D" alt="Gratis">
  <a href="https://paypal.me/dammilpizzo"><img src="https://img.shields.io/badge/sostieni-PayPal-090B0D?style=for-the-badge&logo=paypal&logoColor=white&labelColor=FF7A3D" alt="Sostieni Monitor Basalt CMD con PayPal"></a>
</p>

<p align="center">
  <a href="https://github.com/Vincisus/Monitor-Basalt-CMD/releases/latest/download/Monitor-Basalt-CMD.zip"><img src="https://img.shields.io/badge/%E2%AC%87%20%20Scarica-Monitor--Basalt--CMD.zip-090B0D?style=for-the-badge&labelColor=FF7A3D" alt="Scarica Monitor-Basalt-CMD.zip" height="52"></a>
</p>

<p align="center"><sub>Windows 10 e 11 · macOS · Linux · circa 40 KB · serve Python 3 · <a href="https://github.com/Vincisus/Monitor-Basalt-CMD/releases/latest">tutte le versioni</a></sub></p>

<p align="center">
  Il monitor della pagina web di <a href="https://github.com/jesdga95/basalt">Basalt</a>, dentro una finestra del terminale:<br>
  velocità di scrittura e di lettura, esperti in VRAM, scheda video, memoria, richieste, log e benchmark.<br>
  Trova da solo il tuo Basalt, non installa niente e non serve il browser.
</p>

<br>

<p align="center">
  <img src="docs/media/monitor.png" width="92%" alt="Monitor Basalt CMD: decodifica 276,6 tok/s, prefill 1.191 tok/s, mappa degli esperti e richieste recenti">
</p>

<br>

## Avvialo in 3 passi

**1. Scarica il monitor.** Clicca [**Scarica Monitor-Basalt-CMD.zip**](https://github.com/Vincisus/Monitor-Basalt-CMD/releases/latest/download/Monitor-Basalt-CMD.zip) ed estrai la cartella dove vuoi, per esempio accanto a Basalt.

**2. Accendi Basalt** come fai di solito. Il monitor lo cerca da solo sulle porte `8080` (quella di serie di Basalt), `8090`, `8081`, `8000` e `8888`. Se Basalt non è ancora acceso, il monitor aspetta e si collega appena risponde.

**3. Fai doppio clic sull'avviatore del tuo sistema:**

| Sistema | File da aprire |
|---|---|
| **Windows** | `Avvia Monitor Basalt.bat` |
| **macOS** | `Avvia Monitor Basalt.command`: la prima volta clic destro → **Apri** → **Apri**, perché il file non è firmato |
| **Linux** | da terminale, nella cartella: `sh avvia-monitor-basalt.sh` |

Fatto. Per uscire premi `q`.

<details>
<summary><b>Non hai Python?</b></summary>

<br>

Il monitor usa solo Python 3, senza pacchetti da installare. Se manca, l'avviatore te lo dice. Installalo così e rifai doppio clic:

- **Windows:** da [python.org](https://www.python.org/downloads/), spuntando **Add python.exe to PATH**, oppure in PowerShell `winget install Python.Python.3.13`
- **macOS:** da [python.org](https://www.python.org/downloads/) oppure `brew install python`
- **Linux:** `sudo apt install python3`, o il gestore pacchetti della tua distribuzione

</details>

<br>

## Cosa mostra

In alto ci sono sempre i tre numeri che contano, con il grafico dell'ultimo minuto:

| Riquadro | Cosa leggi |
|---|---|
| **Decodifica** | i token al secondo mentre il modello scrive (in tempo reale, o quelli dell'ultima richiesta) |
| **Prefill** | i token al secondo mentre legge il prompt, quanti token ha letto e quanti erano già in cache |
| **Esperti** | quanti esperti del modello stanno in VRAM, quanti arrivano dalla RAM o dal disco, con la mappa colorata di quelli usati |

Sotto ci sono quattro schede:

| Tasto | Scheda |
|---|---|
| `1` | **Richieste**: le ultime richieste con ora, token scritti, tok/s e durata, più i totali della sessione |
| `2` | **Slot**: ogni slot con contesto usato, cache, drafting (bozze accettate) e lookup degli esperti |
| `3` | **Hardware**: carico, potenza e temperatura della GPU, VRAM divisa per uso, CPU, RAM e lettura dal disco |
| `4` | **Log**: il log di Basalt in diretta, scorribile con `↑` `↓` `PgSu` `PgGiù` `Home`, e `f` per tornare in fondo |

<p align="center">
  <img src="docs/media/hardware.png" width="92%" alt="La scheda Hardware: GPU RTX 5060 Ti con carico, potenza, temperatura e VRAM">
</p>

E poi qualche tasto in più:

| Tasto | Cosa fa |
|---|---|
| `b` | **benchmark**: quattro prompt fissi (conversazione, JSON, prosa, prefill da 16K), gli stessi della pagina web, quindi i risultati sono confrontabili |
| `s` | i migliori risultati della sessione, in decodifica e in prefill |
| `m` | i modelli: carica quello scelto con `Invio`, spegnilo con `u` |
| `i` | indirizzo del server, API e percorso del modello |
| `w` | nel log mostra solo gli avvisi |
| `g` | mostra o nasconde la scritta BASALT in alto |
| `q` | esci |

<br>

## Se Basalt non è sul solito posto

Aggiungi un'opzione al comando, oppure dentro l'avviatore dopo `basalt-tui.py`:

```
python basalt-tui.py --port 9000                      # Basalt su questo PC, porta diversa
python basalt-tui.py --url http://192.168.1.20:8080   # Basalt su un altro PC della rete
python basalt-tui.py --key LA_TUA_CHIAVE              # server protetto da chiave API
```

Al posto delle opzioni puoi usare le variabili `BASALT_URL` e `BASALT_KEY`. Se i caratteri escono come quadratini, prova `--ascii`. Per i grafici a curve morbide usa `--braille`: serve un font come Cascadia, che è quello di serie di Windows Terminal.

<br>

## Come è fatto

È un solo file Python, `basalt-tui.py`, che usa solo la libreria standard. Legge gli stessi flussi della pagina web di Basalt (`/api/state/stream` e `/api/logs/stream`) e ne ripete la logica: stessi valori, stessi colori, stessi tier degli esperti. Non modifica niente nel server: le uniche richieste che manda sono quelle che chiedi tu, cioè il benchmark e il carica/spegni modello.

Il monitor l'ha scritto **Qwen4 35B** (A3B), che gira in locale proprio su Basalt. L'ho testato sul mio PC, con una RTX 5060 Ti da 16 GB, insieme al mio Basalt 0.7.3. Le immagini qui sopra vengono da lì.

Basalt è un progetto di [jesdga95](https://github.com/jesdga95/basalt) con licenza MIT. Questo monitor non è ufficiale. È rilasciato con licenza [MIT](LICENSE).
