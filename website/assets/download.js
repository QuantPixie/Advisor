// The download page, after site.js. It marks the installer for the reader's own system. Nothing
// about the device leaves the browser.
const agent = navigator.userAgent;
const touch = navigator.maxTouchPoints > 1;
const phone = /Android|iPhone|iPad|iPod/.test(agent) || (/Macintosh/.test(agent) && touch);
const system = phone ? null : /Windows/.test(agent) ? "windows" : /Macintosh/.test(agent) ? "mac" : /Linux|X11/.test(agent) ? "linux" : null;
$(".phone").hidden = !phone;
if (system) $(`[data-os="${system}"]`).setAttribute("data-mine", "");
