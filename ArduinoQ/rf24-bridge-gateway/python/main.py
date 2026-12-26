from arduino.app_utils import App

# The Linux side of the gateway (TUN + routing) runs as a native service on the
# board, talking to the router socket directly, so it owns "rf24_rx" / "rf24_tx".
# Nothing here provides or calls them, to avoid conflicting registrations.

App.run()
