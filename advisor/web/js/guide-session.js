// Local to guide.html. This document never reads, creates or authenticates a service session.
export async function readSession() {
  return { language: new URLSearchParams(location.search).get("lang") === "en" ? "en" : "zh", auth_required: false };
}
