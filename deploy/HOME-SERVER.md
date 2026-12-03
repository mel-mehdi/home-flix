# HomeFlix on your other PC (Windows)

The other PC runs HomeFlix and a free Cloudflare link day and night, so this PC can be off.
No router or firewall changes: visitors reach it through the Cloudflare tunnel.

## 1. On this PC: pack HomeFlix

In PowerShell, in the HomeFlix folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\make-bundle.ps1
```

This makes `homeflix-bundle.tgz`: the code plus a clean copy of `homeflix.db`. Your `.env` is left out on purpose because it holds your keys.

Copy **`homeflix-bundle.tgz`** and **`.env`** to the other PC with a USB stick or a shared folder. Don't send `.env` by chat or e-mail.

## 2. On the other PC: unpack and set up (once)

1. Make a folder, for example `C:\HomeFlix`, and put both files in it.
2. Open PowerShell in that folder and run:

```powershell
tar -xzf homeflix-bundle.tgz
powershell -ExecutionPolicy Bypass -File .\deploy\setup-home-server.ps1 -NoSleep
```

The setup script does the following:

| Step | What happens |
|---|---|
| Python | Installs Python 3.13 with winget if it's missing |
| Packages | Creates `.venv` and installs HomeFlix's packages plus `waitress`, the web server for Windows |
| Tunnel | Installs `cloudflared` with winget if it's missing |
| Start at sign-in | Adds the scheduled task **HomeFlix server**. It starts HomeFlix and the link each time you sign in, and restarts either one if it stops |
| `-NoSleep` | Stops the PC from sleeping while it's plugged in (leave the flag out to keep your sleep settings) |

At the end it prints the public link, `https://….trycloudflare.com`, and saves it in `tunnel-url.txt`.

## 3. Everyday use (on the other PC)

| To | Do |
|---|---|
| See the current link | Double-click **`Start HomeFlix server.bat`** |
| Stop HomeFlix | `powershell -ExecutionPolicy Bypass -File .\deploy\home-server.ps1 -Stop` |
| See what went wrong | Look in the `logs` folder: `server-error.log`, `tunnel.log`, `watch.log` |
| Update to new code | Make a new bundle here and copy it over. There: stop HomeFlix, then run `tar -xzf homeflix-bundle.tgz --exclude=./homeflix.db` and the setup script again. The `--exclude` keeps the server's own database, with everyone's My List and history. `.env` is never in the bundle, so it stays |

## Good to know

- **The link changes** every time the PC restarts or the tunnel restarts. To get a fixed address you need your own domain and a *named* Cloudflare tunnel (free, but it needs a Cloudflare account).
- **Signing in to Windows is required.** The task starts when you sign in, not at boot. To have it start by itself after a power cut, turn on automatic sign-in for that PC.
- **New titles:** with the local `homeflix.db`, the server fetches new titles itself every 6 hours. If `.env` has `DATABASE_URL=postgres…` (Neon), it skips this, because the Vercel cron job already does it.
- **Accounts:** visitors coming through the link need the invite code (`HOMEFLIX_PASSWORD` in `.env`) to create an account.
