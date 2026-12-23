# AI Responder


Diese Applikation dient zur Beantwortung von Fragen mit Hilfe von Kontext, der aus verschiedenen Quellen stammt.

- Aufbau der Applikation

Wo ist was:
Chat: Konfiguration von Chatbots, Prompts, Model, ..

Context: Verwaltung von Collections mit Dokumenten, Anbindung von qdrant als Vector store, Suchfunktion

Crawler: Websiten rekursiv scrapen und Context aktualisieren.

## How to run

docker compose up

## Einstellungen

Als Umgebungsvariablen, siehe `core/settings.py`. Die wichtigsten:

- `SECRET_KEY`: ohne sie startet die Applikation nur mit `DEBUG=on`.
- `DEBUG`: standardmässig aus; `docker-compose.yml` schaltet es für die Entwicklung ein.
- `CORS_ALLOW_ALL_ORIGINS`: `on`, wenn andere Websites die Chatbots im Browser aufrufen. Ohne Angabe gleich wie `DEBUG`.
- `MFA_REQUIRED`: `on` verlangt von allen, die sich anmelden, die Zwei-Faktor-Authentifizierung. Standardmässig ist sie freiwillig.

## Zwei-Faktor-Authentifizierung

Wer angemeldet ist, richtet sie unter `/accounts/mfa/` mit einer Authenticator-App ein. Einen verlorenen Authenticator löscht ein Superuser in der Administration unter «Authenticators».

## How does it work

Websiten werden gescraped, über requests oder selenium, je nach Konfiguration.

Inhalte werden in Datenbank gespeichert, beim Indexieren werden Embeddings generiert und in qdrant gespeichert.
