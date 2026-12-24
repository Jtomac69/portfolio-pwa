# Portafoglio – PWA per iPad (sola lettura)

App web installabile sull'iPad: andamento del portafoglio, P&L per titolo e per settore, portafoglio attuale.
Funziona senza PC acceso.

```
App Docker (mini PC)  ──holdings.enc (cifrato)──▶  GitHub repo  ──Action ogni 30'──▶  GitHub Pages  ──▶  iPad
  pubblica a ogni                                   yfinance: prezzi, cambi,          data.enc (cifrato)
  modifica del portafoglio                          dividendi, intraday 15'
```

- **Dati**: scaricati con yfinance dalla GitHub Action. Ogni 30 minuti dalle 08:10 alle 22:40 ora italiana
  (dalle 09:10 alle 23:40 con l'ora legale) nei giorni feriali, più una chiusura alle 23:20 e una il sabato mattina.
- **Portafoglio**: l'app Docker pubblica posizioni, operazioni e split ogni volta che salvi la configurazione,
  per esempio quando registri un'operazione o correggi un importo. L'iPad vede sempre l'ultimo portafoglio valido.
- **Privacy**: nel repository e sul sito ci sono solo codice e file cifrati con AES-256-GCM. La chiave è
  derivata dalla passphrase (PBKDF2-SHA256, 310.000 iterazioni). Senza la passphrase non si vedono né i
  ticker né le quantità. La passphrase si digita una volta sull'iPad e resta solo lì.

## KPI

| Scheda | Contenuto |
|---|---|
| Andamento | Grafico 1D · 1W (ogni 15 minuti) · 1M · 3M · 6M · YTD · 1Y · 2Y (chiusure giornaliere), in % (time-weighted) o in € (P&L cumulato) |
| Titoli | P&L € e % di ogni titolo nell'orizzonte scelto, ordinabile per % o per €; si possono includere i titoli venduti nel periodo |
| Settori | Rendimento cumulato per settore (stessi orizzonti), tabella P&L, peso e valore |
| Rischio | Regime di volatilità (percentile storico, previsione GARCH, carte di controllo), drawdown in corso con fase e tempi di recupero storici, grafico della distanza dal massimo, rarità del movimento recente, 5 cali peggiori. Calcolati sulla composizione attuale dal 2021, con le stesse funzioni dell'app |
| Portafoglio | Quantità, prezzo, variazione del giorno, valore, peso, carico, P&L da carico |

Metodo: P&L giornaliero = q(t−1)·ΔP + dividendi lordi + effetto di esecuzione delle operazioni del giorno.
Il rendimento % è time-weighted, cioè Dietz giornaliero concatenato: acquisti e vendite non lo falsano.
Riferimenti: GIPS; Bacon, *Practical Portfolio Performance Measurement*, cap. 2. È lo stesso schema dell'app Docker.

## Installazione (una volta, circa 15 minuti)

1. **Crea il repository** su GitHub: `portfolio-pwa`, **Public**.
   GitHub Pages è gratuito solo sui repository pubblici; i dati sono comunque cifrati.
   Non aggiungere né README né .gitignore.
2. **Carica i file** da PowerShell:
   ```powershell
   cd C:\Users\manue\Python\portfolio_pwa
   git init -b main
   git add .
   git commit -m "PWA portafoglio"
   git remote add origin https://github.com/<UTENTE>/portfolio-pwa.git
   git push -u origin main
   ```
3. **Passphrase**: repository → *Settings → Secrets and variables → Actions → New repository secret*.
   Nome `PWA_PASSPHRASE`, valore: almeno 5 parole casuali, per esempio `trota-vela-marmo-sci-lampone`.
   Annotala nel password manager.
4. **Pages**: *Settings → Pages → Build and deployment → Source: **GitHub Actions***.
5. **Token per l'app Docker**: *foto profilo → Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → Generate new token*:
   - Repository access: *Only select repositories* → `portfolio-pwa`
   - Permissions → Repository → **Contents: Read and write** (nient'altro)
   - Expiration: 1 anno, con un promemoria nell'Agenda dell'app
6. **File `.env`** in `C:\Users\manue\Python\portfolio_app` (accanto a `docker-compose.yml`), partendo da
   `.env.example`:
   ```
   PWA_GITHUB_REPO=<UTENTE>/portfolio-pwa
   PWA_GITHUB_TOKEN=github_pat_...
   PWA_PASSPHRASE=trota-vela-marmo-sci-lampone
   ```
   Poi ricostruisci il container, che ha bisogno del pacchetto `cryptography`:
   `docker compose up -d --build`
7. **Prima pubblicazione**: app → ⚙️ Configurazione → **📱 iPad → Pubblica ora**. Nel tab *Actions* del
   repository parte il workflow, che dura 2-3 minuti.
8. **Sull'iPad**: apri `https://<utente>.github.io/portfolio-pwa/` in Safari, inserisci la passphrase, poi
   *Condividi → Aggiungi alla schermata Home*.

## Manutenzione e limiti

- **Workflow fermo dopo 60 giorni**: GitHub sospende i workflow schedulati dei repository pubblici senza
  commit da 60 giorni. Ogni pubblicazione del portafoglio è un commit, quindi basta registrare
  un'operazione ogni due mesi. In caso contrario GitHub manda una mail e il workflow si riattiva dal tab *Actions*.
- **Yahoo può limitare gli IP di GitHub**: il builder ritenta 4 volte. Se un aggiornamento salta, la PWA
  mostra i dati precedenti con la loro data; dopo 26 ore compare un avviso.
- **Prezzi**: possono arrivare con 15-20 minuti di ritardo. P&L lordo: dividendi lordi, nessuna imposta.
  Le operazioni importate dal broker senza importo in € vengono valorizzate a prezzo × cambio del giorno, come nell'app.
- **Sola lettura**: sull'iPad non si modifica nulla; le operazioni si registrano nell'app sul PC.
- **Cambio passphrase**: aggiorna il secret su GitHub e il `.env`, ricrea il container, premi *Pubblica ora*,
  poi sull'iPad usa «Dimentica la passphrase».

## Aspetto

Tema scuro, stessi colori dell'app sul PC (`views/theme.py`). Sotto i 1000 px di larghezza le sezioni stanno in basso,
altrimenti sotto il valore. A ogni modifica di `site/` aumentare il numero di versione in `sw.js` (`pf-vN`) e in
`app.js?v=N` (`index.html` e `sw.js`), altrimenti l'iPad continua a usare i file vecchi.

## Struttura

```
builder/build.py        download yfinance + calcolo + cifratura (gira nella Action)
builder/pwacrypto.py    AES-GCM/PBKDF2 compatibile con WebCrypto (copia identica in portfolio_app/core)
builder/regime.py       regime e drawdown: copia identica di portfolio_app/core/regime.py (aggiornarle insieme)
site/                   la PWA: index.html, app.js, sw.js (offline), manifest, icone
tests/                  pytest sul calcolo (identità P&L, split, pence, proxy, operazioni broker)
.github/workflows/      schedulazione e deploy su Pages (senza commit dei dati)
holdings.enc            portafoglio cifrato, scritto dall'app Docker
```

## Prezzi vecchi o mancanti

Yahoo a volte restituisce solo una parte dei dati, senza segnalare errori. Il builder:

1. completa le chiusure giornaliere con i prezzi a 15 minuti (e a mercato aperto usa il più recente);
2. riscarica uno per uno i titoli mancanti o rimasti a una seduta precedente;
3. se un titolo manca ancora, usa i dati dell'ultima pubblicazione; se non ci sono, lo dichiara.

Nella PWA: scheda **Portafoglio**, data e ora di ogni prezzo (ora di inizio dell'ultimo quarto d'ora); avvisi in alto
per totale incompleto, prezzi non aggiornati e dati più vecchi di 45 minuti in orario di borsa.
Il log delle Actions è pubblico: riporta solo conteggi, mai i nomi dei titoli.
