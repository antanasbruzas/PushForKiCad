import json
import os
import time
import webbrowser

import requests

from .config import *


class AuthError(Exception):
    pass


class AislerAuth:
    """OAuth 2.0 Device Authorization Grant (RFC 8628) with the client ID AISLER designated
    for this plugin, as required by AISLER to add revisions to existing projects."""

    def __init__(self, report, wait=time.sleep):
        self.report = report
        self.wait = wait
        self.refreshed = False
        self.store_path = self._store_path()
        self.store = self._load_store()

    def get_access_token(self):
        tokens = self.store.get('tokens')
        if tokens:
            # Refresh slightly before the token actually expires
            expires_at = tokens.get('expires_at')
            if expires_at is None or expires_at > time.time() + 60:
                return tokens['access_token']
            if tokens.get('refresh_token'):
                try:
                    return self._refresh(tokens['refresh_token'])
                except (AuthError, requests.exceptions.RequestException):
                    pass
        return self._authorize()

    def invalidate(self):
        # AISLER rejected the access token. Try the refresh token once before the user has to
        # sign in again.
        tokens = self.store.get('tokens') or {}
        if tokens.get('refresh_token') and not self.refreshed:
            tokens['expires_at'] = 0
        else:
            self.store.pop('tokens', None)
        self._save_store()

    def _authorize(self):
        rsp = requests.post(baseUrl + '/oauth/authorize_device', data={
            'client_id': oauthClientId,
            'scope': oauthScope,
        }, timeout=30)
        device = self._json(rsp) if rsp.ok else {}
        if 'device_code' not in device:
            raise AuthError('Signing in to AISLER failed (%d). Please push again.' % rsp.status_code)

        # The user confirms the code in the browser. AISLER does not return to the confirmation
        # after signing in to AISLER, so offer to open it again and show the address as well.
        verification_uri = device.get('verification_uri') or baseUrl + '/oauth/device'
        confirmation_url = device.get('verification_uri_complete') or verification_uri
        self.report(60, 'Please confirm the code %s in your browser to sign in to AISLER. If AISLER does not show the code after signing in, click "Open AISLER again" or open %s and enter it there.' % (device.get('user_code', ''), verification_uri), link=confirmation_url)
        webbrowser.open(confirmation_url)

        interval = int(device.get('interval') or 5)
        deadline = time.time() + int(device.get('expires_in') or 300)
        while time.time() < deadline:
            self.wait(interval)
            try:
                rsp = self._post_token({
                    'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
                    'device_code': device['device_code'],
                    'client_id': oauthClientId,
                })
            except requests.exceptions.RequestException:
                rsp = None
            if rsp is None or rsp.status_code == 429 or rsp.status_code >= 500:
                # The code stays valid, so a temporary problem must not end the sign-in. Poll
                # less often from now on, as RFC 8628 requires after a connection timeout.
                interval += 5
                continue
            if rsp.status_code == 200:
                return self._store_tokens(rsp, None)

            error = self._json(rsp).get('error')
            if error == 'authorization_pending':
                continue
            if error == 'slow_down':
                interval += 5
                continue
            if error == 'access_denied':
                raise AuthError('Signing in to AISLER was cancelled. Please push again to sign in.')
            if error == 'expired_token':
                break
            raise AuthError('Signing in to AISLER failed (%s). Please push again.' % (error or rsp.status_code))

        raise AuthError('Signing in to AISLER timed out. Please push again.')

    def _refresh(self, refresh_token):
        rsp = self._post_token({
            'grant_type': 'refresh_token',
            'refresh_token': refresh_token,
            'client_id': oauthClientId,
        })
        if rsp.status_code != 200:
            raise AuthError('Refreshing the AISLER sign-in failed (%d).' % rsp.status_code)
        self.refreshed = True
        return self._store_tokens(rsp, refresh_token)

    def _post_token(self, data):
        return requests.post(baseUrl + '/oauth/token', data=data, timeout=30)

    def _store_tokens(self, rsp, previous_refresh_token):
        tokens = self._json(rsp)
        if 'access_token' not in tokens:
            raise AuthError('Signing in to AISLER failed. Please push again.')

        # Keep the previous refresh token if the server does not rotate it
        expires_in = tokens.get('expires_in')
        self.store['tokens'] = {
            'access_token': tokens['access_token'],
            'refresh_token': tokens.get('refresh_token') or previous_refresh_token,
            'expires_at': time.time() + int(expires_in) if expires_in else None,
        }
        self._save_store()
        return tokens['access_token']

    @staticmethod
    def _json(rsp):
        try:
            data = rsp.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _store_path(self):
        try:
            directory = pcbnew.SETTINGS_MANAGER.GetUserSettingsPath()
        except Exception:
            directory = os.path.expanduser('~')
        return os.path.join(directory, tokenStoreFilename)

    def _load_store(self):
        try:
            with open(self.store_path, 'r') as f:
                stores = json.load(f)
            return stores.get(baseUrl, {})
        except (OSError, ValueError):
            return {}

    def _save_store(self):
        try:
            with open(self.store_path, 'r') as f:
                stores = json.load(f)
        except (OSError, ValueError):
            stores = {}
        stores[baseUrl] = self.store

        # Tokens grant access to the AISLER account, so restrict access to the current user
        try:
            fd = os.open(self.store_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(stores, f)
        except OSError:
            # Tokens stay valid for this push, the user has to sign in again next time
            pass
