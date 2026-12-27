# The runner image plus libraries that JavaScript and Electron CI jobs often install with apt on
# every job: libsecret and pkg-config (keychain helpers), Xvfb and Electron's libraries (launch
# checks). Playwright still adds Chromium's own libraries if one is missing.
FROM myoung34/github-runner:ubuntu-noble@sha256:17334356b8b3714eb441c24b525d4a36667d3479e99f94700c977b86e79b8566
RUN apt-get update \
 && apt-get install -y --no-install-recommends libsecret-1-dev pkg-config xvfb xauth \
      libgtk-3-0t64 libnss3 libgbm1 libasound2t64 libxss1 libxtst6 libnotify4 libatk-bridge2.0-0t64 \
      libdrm2 libxkbcommon0 libcups2t64 \
 && rm -rf /var/lib/apt/lists/*
# compose.yaml says which container runs which. A new ENTRYPOINT drops the base image's CMD, so it
# is repeated here.
COPY runner-start.sh register.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/runner-start.sh /usr/local/bin/register.sh
ENTRYPOINT ["/usr/local/bin/runner-start.sh"]
CMD ["./bin/Runner.Listener", "run", "--startuptype", "service"]
