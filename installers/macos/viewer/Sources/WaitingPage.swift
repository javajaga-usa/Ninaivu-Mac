import Foundation

/// What the window shows while the server cannot be reached: one page that
/// asks again every few seconds and opens the page that was asked for as soon
/// as Ninaivu answers. Before it, a line of plain text stayed there until
/// somebody thought of View → Reload.
enum WaitingPage {
    /// On every answer the helper gives for a server that is away, so the page
    /// can tell the helper's own "not yet" from an answer of the server's.
    static let mark = "X-Ninaivu-Viewer-Waiting"

    /// A page being opened, as against something a page asks for: only that
    /// is answered with a page, and only a GET is safe to ask for again.
    static func suits(_ request: IncomingRequest) -> Bool {
        guard request.method == "GET",
              request.header("Accept")?.lowercased().contains("text/html") == true else { return false }
        guard let use = request.header("Sec-Fetch-Dest")?.lowercased() else { return true }
        return use == "document"
    }

    static func html(server: String, reason: String) -> String {
        """
        <!DOCTYPE html>
        <html lang="en"><head><meta charset="utf-8"><title>Waiting for Ninaivu</title>
        <style>
        :root { color-scheme: light dark; }
        body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
               font: 15px/1.5 -apple-system, system-ui, sans-serif; background: Canvas; color: CanvasText; }
        main { max-width: 440px; padding: 32px; text-align: center; }
        h1 { font-size: 22px; font-weight: 600; margin: 0 0 8px; }
        p { margin: 0 0 16px; overflow-wrap: anywhere; }
        .quiet { font-size: 13px; opacity: .7; }
        </style></head><body><main>
        <h1>Waiting for Ninaivu</h1>
        <p role="status">It may be starting, or this Mac may be offline. This page opens your photographs by itself as soon as Ninaivu answers.</p>
        <p class="quiet">Trying \(escaped(server))<br>\(escaped(reason))</p>
        <p class="quiet">If the address has changed, choose Change Server… in the Ninaivu Viewer menu (⌘,).</p>
        </main><script>
        (function () {
          var timer = 0, asking = false;
          function later() { clearTimeout(timer); timer = setTimeout(ask, 3000); }
          function ask() {
            if (asking) return;
            asking = true;
            clearTimeout(timer);
            var stop = new AbortController();
            var limit = setTimeout(function () { stop.abort(); }, 10000);
            fetch('/healthz', { cache: 'no-store', signal: stop.signal }).then(function (answer) {
              if (answer.headers.has('\(mark)') || answer.status >= 502) throw 0;
              location.reload();
            }).catch(function () { asking = false; later(); })
              .then(function () { clearTimeout(limit); });
          }
          addEventListener('online', ask);
          document.addEventListener('visibilitychange', function () { if (!document.hidden) ask(); });
          later();
        })();
        </script></body></html>
        """
    }

    private static func escaped(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }
}
