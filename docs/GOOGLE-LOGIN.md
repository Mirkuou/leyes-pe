# Signing in with Google: what to set, and where

**The only manual step for the whole sign-in is two lines in `.env`.** Everything else (the session,
the cookie, the `state`, the expiry) already works with its default values. This document walks through
the Google console to get those two lines.

**You can leave it for later.** The server starts without credentials and serves the interface; when you
press «Continuar con Google», the sign-in screen itself says which of the two variables is missing and
points to this document.

## 1. The project

1. Go to <https://console.cloud.google.com/> with the account that will own the project. **The account
   matters**: whoever holds it is the one who can add and remove people.
2. Top left, the project selector → **New project**. Any name will do (`leyes-pe` is fine); create it.
3. Wait until the selector shows the new project before going on. Everything below happens **inside** it,
   and it is easy to configure the wrong project.

## 2. The consent screen, in Testing mode

Menu → **APIs & Services** → **OAuth consent screen**.

1. User type: **External**. (**Internal** only exists with Google Workspace, and restricts access to your
   own organisation.)
2. Fill in the required fields: application name, support email, developer email. The person signing in
   will read this, so use the real name.
3. **Scopes**: do not add any by hand. The three that are requested (`openid`, `email`, `profile`) are
   basic and do not need to be declared here.
4. **Leave the application in «Testing» and do NOT press «Publish»**. Publishing it would require going
   through Google's verification; in Testing it works the same and admits up to **100 email addresses**.
5. **Test users** → add the addresses that will be allowed in, one by one, **including yours**. An address
   that is not on that list gets an "Access blocked" page from Google and never reaches this server.

   That list decides who gets in, and the server does not duplicate it: to add or remove someone, do it
   here.

## 3. The credentials

Menu → **APIs & Services** → **Credentials** → **Create credentials** → **OAuth client ID**.

1. Application type: **Web application**.
2. **Authorised redirect URIs** → Add URI, and paste exactly this:

   ```
   http://127.0.0.1:8000/auth/callback
   ```

   **Character by character.** Google compares the whole string: `localhost` is **not** `127.0.0.1`,
   `https` is not `http`, the port counts and so does a trailing slash. If it does not match, the sign-in
   dies with `redirect_uri_mismatch` before reaching our code.

   When there is a domain, add **another** URI (`https://your-domain/auth/callback`) without removing this
   one: the console accepts several, so the same project works locally and in production.

3. Create. Google shows a window with the **Client ID** and the **Client secret**. Copy both now.

## 4. The two lines in `.env`

Open `.env` at the root of the repo (if it does not exist, copy `.env.example`) and paste:

```
GOOGLE_CLIENT_ID=...........apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-...........
```

**The names are exactly those two**, in upper case. Three things to watch:

- **No quotes and no spaces around the value.** A stray space is invisible and produces an
  `invalid_client` from Google that does not say what is wrong.
- **`.env` does not go into git.** The `client_secret` only travels in the body of a request from this
  server to Google. It does not appear in the logs (the secret fields are left out of the `repr` of
  `Config`, and a test pins that) nor in the URL the browser opens.
- **The `client_id` is public.** It travels in the Google URL that the browser opens, so there is no need
  to hide it.

## 5. The rest, which has a default and needs no changes

| Variable | Default | When to change it |
|---|---|---|
| `GOOGLE_REDIRECT_URI` | `http://127.0.0.1:8000/auth/callback` | With your own domain. It must still match the console. |
| `SESSION_DAYS` | `14` | To make the session last longer or shorter. These are **sliding** days: each use renews it, so it means "14 days without using it", not "14 days since signing in". |
| `SESSION_SECRET` | empty | Empty is fine. One is generated per process, with a warning; all you lose is that a restart invalidates the sign-ins that were half done at that moment. To set one: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `SECURE_COOKIE` | `false` | **Leave it at `false` while the server listens on `http://127.0.0.1`.** A `Secure` cookie does not travel over `http`, so with `true` you would sign in and find yourself signed out. Set it to `true` once there is TLS. |

## 6. Checking it

Start the server (`start-server.bat`) and open <http://127.0.0.1:8000>.

- **Without credentials**: you see the sign-in screen and, when you press the button, a note on that same
  screen names the missing variable and points to this document. That is the system working, not a failure.
  **Credentials are read at startup**, so restart the server after pasting them; the note has a «Volver a
  comprobar» (check again) button so you do not have to reload the page by hand.
- **With credentials and your address on the test list**: the button takes you to Google, you pick an
  account, and you come back signed in.
- **With credentials and an address that is NOT on the list**: Google shows its own "Access blocked". Fix
  it in the console (§2.5), not here.

## 7. Signing in without Google: the operator's key

For the automated smoke test and for trying things locally before doing any of the above:

```
leyes sesion-local --email you@example.com
```

It prints **a single line**, the cookie, ready to paste into the browser or to be captured by a script:

```
leyes_pe_sesion=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

**It is not an HTTP back door**: it adds no route and no startup mode. It is a command that runs with the
database already at hand, like `leyes ingerir`. Anyone who can run it could already write to the `usuario`
table with `psql`.

The account it creates is marked forever with `google_sub = local:<email>`, which can never clash with a
Google `sub` (those are decimal numbers). So it will always be possible to tell which accounts came in
through the operator's console and which through Google.
