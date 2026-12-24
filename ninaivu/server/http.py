"""Threaded HTTP/TLS listener."""
import errno
import ssl
import threading

from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler, load_ssl_context

#: Connections served at once when nothing else is said: Werkzeug starts a
#: thread for each, and with nothing bounding them a handful of video players
#: and phones was enough to make the machine start threads until it could not.
DEFAULT_CONNECTIONS = 32
#: Seconds a connection may sit without sending or taking a byte. A browser
#: keeps idle connections open for minutes, and each holds one of the
#: connections above; without this a few phones left on the gallery were
#: enough to keep the next visitor waiting.
IDLE_SECONDS = 30
#: Seconds a new HTTPS connection has to finish saying hello.
HANDSHAKE_SECONDS = 10


class HangingUpSocket(ssl.SSLSocket):
    """A connection whose browser has gone says so. macOS answers a read on
    one with "Invalid argument" or a failure of the SSL library, which
    Werkzeug took for a fault of the page's: a traceback in the log and a
    problem on the console each time a page was closed in the middle of an
    answer."""

    def recv_into(self, buffer, nbytes=None, flags=0):
        try:
            return super().recv_into(buffer, nbytes, flags)
        except ssl.SSLWantReadError:
            raise
        except OSError as exc:
            if exc.errno != errno.EINVAL and not isinstance(exc, ssl.SSLError):
                raise
            raise ConnectionResetError(errno.ECONNRESET, "the browser has gone") from exc


class IdleClosingHandler(WSGIRequestHandler):
    timeout = IDLE_SECONDS

    def handle(self):
        # The TLS handshake, on this connection's own thread and against a
        # clock. It used to happen inside accept(), on the serving loop's
        # thread with no timeout, so one connection that opened and then said
        # nothing (a phone dropping off Wi-Fi or Tailscale mid-handshake, a
        # browser's speculative connection) froze the whole port: no page, and
        # no answer to the control panel's Stop, until the process was killed.
        handshake = getattr(self.connection, 'do_handshake', None)
        if handshake is not None:
            try:
                self.connection.settimeout(HANDSHAKE_SECONDS)
                handshake()
                self.connection.settimeout(self.timeout)
            except (OSError, ValueError):       # SSLError and timeouts included
                return
        super().handle()

    def log_error(self, format, *args):  # noqa: A002 - the base class's name
        # A connection closed for sitting idle past IDLE_SECONDS is this
        # handler doing its job, not a fault: a phone keeping a connection
        # open over Tailscale did it every few minutes, and each one landed in
        # the log, and on the console's list of recent problems, as an ERROR.
        if format.startswith("Request timed out"):
            self.log("debug", format, *args)
            return
        super().log_error(format, *args)


class ExclusiveThreadedServer(ThreadedWSGIServer):
    allow_reuse_address = True
    allow_reuse_port = False
    #: Set per server by make_threaded_server.
    max_connections = DEFAULT_CONNECTIONS

    def __init__(self, host, port, app, handler=None, passthrough_errors=False,
                 ssl_context=None, fd=None):
        super().__init__(host, port, app, handler, passthrough_errors, None, fd)
        if ssl_context is not None:
            if isinstance(ssl_context, tuple):
                ssl_context = load_ssl_context(*ssl_context)
            # Accepting a connection takes no time at all; the handshake is
            # the handler's (see IdleClosingHandler.handle).
            ssl_context.sslsocket_class = HangingUpSocket
            self.socket = ssl_context.wrap_socket(
                self.socket, server_side=True, do_handshake_on_connect=False)
            self.ssl_context = ssl_context

    def process_request(self, request, client_address):
        # At most max_connections threads. A connection beyond them waits in
        # the listening queue until one ends, rather than costing a thread
        # (and a database connection) of its own.
        slots = self.__dict__.setdefault(
            '_slots', threading.BoundedSemaphore(self.max_connections))
        # In slices, because this is the serving loop's own thread: waiting
        # outright would leave a stop waiting for a slot as well.
        while not slots.acquire(timeout=0.5):
            if getattr(self, '_BaseServer__shutdown_request', False):
                self.shutdown_request(request)
                return
        try:
            super().process_request(request, client_address)
        except BaseException:
            slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_threaded_server(host, port, app, ssl_files=None, threads=None):
    """The listener HTTPS uses. *threads* is the plan's web threads:
    with keep-alive, a browser holds several connections open while idle, so
    the bound is a few connections for each thread, never fewer than 32."""
    server = ExclusiveThreadedServer(host, port, app, handler=IdleClosingHandler,
                                     ssl_context=ssl_files)
    if threads:
        server.max_connections = max(DEFAULT_CONNECTIONS, 4 * int(threads))
    return server
