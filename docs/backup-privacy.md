# Privacy of the backups in Google Drive

This page is about the Google app that a person makes for
[backups in Google Drive](runbook.md#a-copy-somewhere-else-optional). Each person makes their own, in their own
Google account, and is its only user. The project's authors don't run it and receive nothing from it.

- **What it can reach:** only the files it created in your Drive (the scope `drive.file`). It can't see the rest of
  your Drive.
- **What it stores there:** your server's backups, encrypted before they leave your server. Google can't read them,
  and neither can the computer that passes them on.
- **Who gets your data:** nobody else. There are no statistics, no advertising and no third parties.
- **How to end it:** remove the app at <https://myaccount.google.com/connections>, and delete the folder
  `homeserver-backups` from your Drive.
