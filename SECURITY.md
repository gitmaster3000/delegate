# Security

**Report a problem privately:** on GitHub, open the **Security** tab and choose **Report a vulnerability**. Please do not open a public issue for it.

What to know before you use Delegate:

- **Agents run on your computer.** With the "edit" permission they can change files and run commands as you. Use projects you can restore. Codex always runs with full access.
- **Prompts and code leave your computer.** They go to the companies whose models you choose.
- **The dashboard listens on this computer only.** It refuses requests from other websites and from other computers.
- **Keys:** your OpenRouter key is kept in Claude's plugin settings. OpenCode keeps a copy in its own settings file on your computer. Other secrets are kept in the macOS keychain, or in a private file on Linux.
- **Your Claude and Codex sign-ins** are handled by those programs. Delegate starts them and never reads their tokens.

Fixes go into the newest version only.
