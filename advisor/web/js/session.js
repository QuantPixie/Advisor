/** Read the reader's language and the page build before rendering anything. */
export async function readSession() {
  try {
    return await (await fetch("/api/session", { credentials: "same-origin" })).json();
  } catch {
    return null;  // nobody answered: the page as it is written
  }
}
