/* PWA glue (design.md §6, flows.md: install prompt): register the service
   worker and offer the install hint until installed or dismissed. */

const DISMISS_KEY = "install-hint-dismissed";

// Service workers need a secure context; plain-http instances simply skip
// registration and keep working online.
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js");
}

// The connection state (design.md §6): a plain bar while the device has no
// connection, gone the moment it returns. navigator.onLine is the same signal
// the outbox queues on, so the bar and the queue never disagree.
const offlineBanner = document.getElementById("offline-banner");

function updateOfflineBanner() {
  if (offlineBanner) {
    offlineBanner.hidden = navigator.onLine;
  }
}

window.addEventListener("offline", updateOfflineBanner);
window.addEventListener("online", updateOfflineBanner);
updateOfflineBanner();

const hint = document.getElementById("install-hint");
const hintText = document.getElementById("install-hint-text");
const installButton = document.getElementById("install-hint-install");
const dismissButton = document.getElementById("install-hint-dismiss");

if (hint) {
  const standalone =
    window.matchMedia("(display-mode: standalone)").matches ||
    navigator.standalone === true;
  const dismissed = localStorage.getItem(DISMISS_KEY) !== null;

  if (!standalone && !dismissed) {
    if (/iPad|iPhone|iPod/.test(navigator.userAgent)) {
      // iOS has no beforeinstallprompt (design.md §6): show the steps.
      hintText.textContent =
        "To install: tap the Share button, then Add to Home Screen.";
      hint.hidden = false;
    } else {
      window.addEventListener(
        "beforeinstallprompt",
        (event) => {
          event.preventDefault();
          hintText.textContent = "Add threebeers to your device.";
          installButton.hidden = false;
          installButton.addEventListener("click", () => {
            if (typeof event.prompt === "function") {
              event.prompt();
            }
            dismiss();
          });
          hint.hidden = false;
        },
        { once: true }
      );
      window.addEventListener("appinstalled", dismiss);
    }
  }

  dismissButton.addEventListener("click", dismiss);
}

function dismiss() {
  localStorage.setItem(DISMISS_KEY, "1");
  hint.hidden = true;
}