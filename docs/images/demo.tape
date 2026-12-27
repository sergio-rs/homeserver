# Records docs/images/demo.gif, the installer's first run: `vhs docs/images/demo.tape` from the repo
# root (https://github.com/charmbracelet/vhs, with ttyd, ffmpeg and a colour emoji font installed).
# It runs the real `./homeserver init` on a copy of the tracked files in /tmp/you/homeserver, with HOME set
# to /tmp/you, so the answers and the data folder land there; the folder is deleted at the end.
# The one thing it leaves on the machine is Docker's `proxy` network, which init creates.
# The theme is the brand's dark card and foreground (docs/brand.md) with the CLI's palette (cli/ui.py) as
# its colours, and the terminal says it takes 24-bit colour, so the shades on screen are the palette's own.
# Record again after a change to init's questions or to the palette; keep the result under 3 MB.
Output docs/images/demo.gif
Require docker
Set Shell bash
Set FontSize 16
Set Width 1000
Set Height 620
Set Padding 24
Set Framerate 12
Set TypingSpeed 60ms
Set Theme { "name": "homeserver", "background": "#171717", "foreground": "#fafafa", "cursor": "#fafafa", "selection": "#404040", "black": "#262626", "red": "#ff6467", "green": "#6dc88f", "yellow": "#e8be62", "blue": "#74a7e8", "magenta": "#74a7e8", "cyan": "#74a7e8", "white": "#fafafa", "brightBlack": "#737373", "brightRed": "#ff6467", "brightGreen": "#6dc88f", "brightYellow": "#e8be62", "brightBlue": "#74a7e8", "brightMagenta": "#74a7e8", "brightCyan": "#74a7e8", "brightWhite": "#fafafa" }

Hide
Type `rm -rf /tmp/you && mkdir -p /tmp/you/homeserver && git ls-files -z | xargs -0 cp --parents -t /tmp/you/homeserver && export HOME=/tmp/you PS1='$ ' COLORTERM=truecolor && unset NO_COLOR && cd ~/homeserver && clear`
Enter
Sleep 1s
Show

Type "./homeserver init"
Sleep 500ms
Enter
Sleep 3s
Down
Sleep 700ms
Up
Sleep 1.2s
Enter
Sleep 2.5s
Enter
Sleep 3s
Enter
Sleep 2.5s
Type "tail1234.ts.net"
Sleep 600ms
Enter
Sleep 2s
Type "tskey-auth-demo"
Sleep 600ms
Enter
Sleep 2.5s
Enter
Sleep 2s
Enter
Sleep 1.5s
Type "GB"
Sleep 600ms
Enter
Sleep 2s
Enter
Sleep 2s
Enter
Sleep 8s

Hide
Type `cd / && rm -rf /tmp/you`
Enter
Sleep 500ms
