// Intercepted pages need no network. Chromium can only reach loopback fixtures directly.
const { chromium: engine } = await import(process.env.PLAYWRIGHT_SOURCE);
export const chromium = {
  launch: options => engine.launch({
    ...options,
    args: ["--proxy-server=http://127.0.0.1:1", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  }),
};
