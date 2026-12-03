# Privacy

Healthopotamus is software you run yourself. It has no server, no accounts and no analytics.

- **What it collects:** the data you connect it to (for example your Oura sleep, readiness and activity data). That data is written only to a SQLite database in a folder on your own computer.
- **Where data goes:** nowhere else. The only network requests are to the official APIs of the sources you turn on (currently `api.ouraring.com`), to download your own data.
- **Credentials:** OAuth tokens and client secrets are stored in that same local folder and are never sent anywhere except the source's own sign-in endpoint.
- **Sharing:** the authors never receive, see or store your data. If you connect the database to an AI assistant or another tool, that tool's own privacy terms apply to whatever you let it read.
- **Deleting your data:** delete the data folder (`%LOCALAPPDATA%\healthopotamus` on Windows, `~/.local/share/healthopotamus` elsewhere), and revoke the app's access in your Oura account settings.

## Terms

Healthopotamus is provided under the [MIT License](LICENSE), "as is", without warranty. It is not a medical device and does not give medical advice.
