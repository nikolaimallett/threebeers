/* PWA glue (design.md §6): register the service worker. The install prompt
   joins this file in slice 3. */

// Service workers need a secure context; plain-http instances simply skip
// registration and keep working online.
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js");
}