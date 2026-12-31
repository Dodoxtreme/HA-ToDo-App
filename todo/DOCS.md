# ToDo

Die App meldet dich mit deinem Home-Assistant-Konto an. Jede Person braucht dafür ein eigenes Konto.

- **Nur ich:** Dieses ToDo siehst nur du.
- **Gemeinsam:** Ihr seht es beide und könnt es abhaken.
- **Vorschlag:** Zählt erst, wenn die andere Person annimmt.
- Bereiche und Räume gelten für beide, Einstellungen und Eingang nur für dich.

Wer die App nutzen darf, legst du in der App unter **Einstellungen** fest. Habt ihr euch ausgesperrt, schalte in der Konfiguration
dieser App `zugriff_zuruecksetzen` ein, starte sie neu und schalte die Option wieder aus.

Die Daten liegen lokal in einer Datenbank und sind in jedem Home-Assistant-Backup enthalten, das diese App einschließt.
Vor größeren Umstellungen legt die App zusätzlich eine Kopie im Ordner `backups` ihrer Daten an.
Wer Home Assistant oder dessen Backups verwaltet, kann technisch auch private ToDos lesen.
