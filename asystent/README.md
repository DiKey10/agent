# Asystent na Telegramie

Piszesz do swojego bota na Telegramie, a odpowiada Claude, który ma dostęp do
Twoich konektorów z claude.ai (Kalendarz, Dysk, Metricool, YouTube…). Odpowiada
tylko Tobie i do nikogo innego nie pisze.

Całość to Claude Code na Twoim komputerze z
[oficjalną wtyczką Telegrama](https://code.claude.com/docs/en/channels). W tym
folderze są tylko ustawienia:

- `CLAUDE.md` – jak asystent ma się zachowywać; zmieniaj śmiało,
- `.claude/settings.json` – co może robić bez pytania (samo czytanie).

O zgodę na resztę zapyta na Telegramie przyciskami **Allow** / **Deny**.

## Pierwsze uruchomienie

Potrzebujesz [Claude Code](https://code.claude.com/docs/en/quickstart) i
[Bun](https://bun.sh/docs/installation).

1. Na Telegramie napisz do [@BotFather](https://t.me/BotFather) `/newbot`
   i skopiuj token.
2. W tym folderze uruchom `claude`, potwierdź, że ufasz folderowi (bez tego reguły
   z `settings.json` nie działają), zaloguj się kontem claude.ai (`/login`) i wpisz:

   ```
   /plugin install telegram@claude-plugins-official
   ```

   Wybierz zakres „user”, a potem:

   ```
   /reload-plugins
   ```

   ```
   /telegram:configure TWÓJ_TOKEN
   ```

3. Wyjdź (`/exit`) i uruchom asystenta:

   ```bash
   claude --channels plugin:telegram@claude-plugins-official
   ```

4. Napisz cokolwiek do swojego bota. Dostaniesz kod, który wpisujesz w Claude Code:

   ```
   /telegram:access pair KOD
   ```

   Następnie zamknij dostęp dla wszystkich innych:

   ```
   /telegram:access policy allowlist
   ```

Później wystarczy sam krok 3.

## Gdy coś nie działa

- **Bot milczy.** Działa tylko, gdy komputer jest włączony, a okno z kroku 3
  otwarte.
- **Bot nie widzi kalendarza ani innych konektorów.** Wpisz `/mcp`. Konektory
  ładują się tylko przy logowaniu kontem claude.ai; ustawiona zmienna
  `ANTHROPIC_API_KEY` je wyłącza.
- **Bot raz odpowiada, raz nie.** Ten sam token może obsługiwać tylko jeden
  program naraz. Do `rolki telegram` załóż osobnego bota.
- **Pyta o zgodę przy samym czytaniu.** Dopisz narzędzie do `allow`
  w `.claude/settings.json`; dokładną nazwę zobaczysz w pytaniu o zgodę.
