"""Enable explicit TikTok studio actions in the active user's installed app."""
from newsflow.gui.tiktok_studio import router
from newsflow.oauth.tiktok_credentials import TikTokClientStore
from newsflow.publishing.tiktok_direct import TikTokDirect

ACTIONS = {"client","connect","creator","post","check"}


def install(app, native_factory):
    auth = app.state.tiktok
    auth.desktop_enabled = auth.http.desktop_enabled = auth.browser.desktop_enabled = True
    class ClientStore(TikTokClientStore):
        def _get_cipher(self):
            return native_factory()
    auth.client = ClientStore(app.state.config.data_dir)
    auth.vault.native_factory = native_factory
    auth.vault.desktop_enabled = True
    app.state.tiktok_direct = TikTokDirect(app.state, app.state.live_publishing.local.inspector)
    app.state.tiktok_direct.recover()
    app.include_router(router)


def wrap(normal, authenticated):
    async def dispatch(scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path","")
            if path.startswith("/api/studio/tiktok/"):
                action = path.removeprefix("/api/studio/tiktok/")
                if ((scope["method"] == "GET" and action == "status") or
                        (scope["method"] == "POST" and action in ACTIONS)):
                    return await authenticated(scope,receive,send)
        return await normal(scope,receive,send)
    return dispatch
