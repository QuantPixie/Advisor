// The viewer has no login and never asks a dashboard for a session.
export async function readSession() {
  return { language: location.pathname.startsWith("/zh/") ? "zh" : "en", auth_required: false };
}
