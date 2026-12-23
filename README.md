# Webnovel Scraper → EPUB & Audiobook (Volumes de 100 + Tradução PT-BR)

Ferramenta simples de terminal para baixar webnovels a partir do link da página principal, **traduzir automaticamente para PT-BR quando estiver em inglês**, gerar livros **EPUB** em **volumes de 100 capítulos** e opcionalmente gerar **Audiobooks em MP3** usando as vozes neurais da Microsoft (grátis, sem chave de API).

## Como usar (EPUB)

No PowerShell (dentro desta pasta):

```powershell
.\baixar.bat https://site-da-novel.com/novel/nome-da-novel
```

Ou sem passar o link (ele pede no terminal):

```powershell
.\baixar.bat
```

- Se a novel estiver em **português**, baixa direto sem traduzir.
- Se a novel estiver em **inglês**, traduz automaticamente para **PT-BR** usando Google Tradutor (grátis, sem chave de API).

## Como gerar Audiobook (Vozes da Microsoft)

### 1. A partir de uma novel que você já baixou (mais rápido!)

```powershell
.\audiobook.bat
```

Ele detecta automaticamente as novels já baixadas no `.cache/` e gera **1 MP3 por capítulo** organizados em pastas de 100 capítulos (com capa, autor, álbum e número da faixa nos metadados ID3).

Para testar só nos 3 primeiros capítulos primeiro:

```powershell
.\audiobook.bat --fim 3
```

### 2. A partir de um arquivo `.epub` existente

```powershell
.\audiobook.bat "output\Minha Novel\Minha Novel - Vol. 01 (Cap. 001-100).epub"
```

### 3. Baixar + traduzir + gerar EPUB e Audiobook de uma vez

```powershell
.\baixar.bat https://site.com/novel/exemplo --audio
```

### Trocar voz e velocidade

A voz padrão é masculina PT-BR (**Antonio** — `pt-BR-AntonioNeural`). Você pode trocar facilmente:

```powershell
.\audiobook.bat --voz francisca --velocidade +15%
.\audiobook.bat --voz thalita --velocidade 1.2x
.\audiobook.bat --listar-vozes
```

Atalhos de voz: `antonio` (`pt-BR-AntonioNeural`), `francisca` (`pt-BR-FranciscaNeural`), `thalita` (`pt-BR-ThalitaMultilingualNeural`), `andrew`, `ava`, `brian`.

## Tradução: Google (grátis) ou Gemini (qualidade literária)

Por padrão, novels em inglês são traduzidas com o **Google Tradutor** (grátis). Para usar a **API do Gemini**:

```powershell
$env:GEMINI_API_KEY="SUA_CHAVE_AQUI"
.\baixar.bat https://www.royalroad.com/fiction/12345/exemplo --tradutor gemini
```

Ou manter no idioma original:

```powershell
.\baixar.bat https://www.royalroad.com/fiction/12345/exemplo --sem-traduzir
```

## Opções úteis (`baixar.bat`)

| Opção | Descrição | Padrão |
|---|---|---|
| `-v`, `--por-volume` | Capítulos por volume EPUB / pasta de áudio | `100` |
| `-i`, `--inicio` | Capítulo inicial | `1` |
| `-f`, `--fim` | Capítulo final | último |
| `-d`, `--delay` | Pausa em segundos entre requisições | `0.5` |
| `-o`, `--saida` | Pasta de saída | `output` |
| `--audio` | Gera também o audiobook em MP3 | desligado |
| `--apenas-audio` | Gera apenas os MP3s (sem EPUB) | desligado |
| `--voz` | Voz Microsoft (`antonio`, `francisca`, `thalita`...) | `antonio` |
| `--velocidade` | Velocidade da voz (`+15%`, `-10%`, `1.2x`) | `+0%` |
| `--sem-traduzir` | Mantém o idioma original | desligado |
| `--tradutor` | Motor de tradução: `google` ou `gemini` | `google` |
| `--apenas-listar` | Mostra dados e total de capítulos sem baixar | desligado |
| `--forcar` | Ignora cache/MP3 existentes e refaz tudo | desligado |

## Onde ficam os arquivos

```
output/<Nome da Novel>/
├── <Nome da Novel> - Vol. 01 (Cap. 001-100).epub
├── <Nome da Novel> - Vol. 02 (Cap. 101-200).epub
└── Audiobook/
    ├── Vol. 01 (Cap. 001-100)/
    │   ├── 001 - Capítulo 1.mp3
    │   ├── 002 - Capítulo 2.mp3
    │   └── ...
    └── Vol. 02 (Cap. 101-200)/
        └── ...
```
