# -*- coding: utf-8 -*-

import json
import logging
import re
import socket

from odoo import _, api, models

_logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-'
    r'[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$'
)
_EXTENSION_RE = re.compile(r'^\d{2,10}$')
_CONTEXT_RE = re.compile(r'^[A-Za-z0-9_.-]{1,80}$')


class FreeSwitchESLClient:
    """Small synchronous ESL client for one or more API commands."""

    def __init__(self, host, port, password, timeout=6):
        self.host = host
        self.port = int(port)
        self.password = password
        self.timeout = timeout
        self.socket = None
        self.buffer = b''

    def __enter__(self):
        self.socket = socket.create_connection(
            (self.host, self.port), timeout=self.timeout,
        )
        self.socket.settimeout(self.timeout)
        self._read_frame()  # auth/request banner
        self.socket.sendall(('auth %s\n\n' % self.password).encode())
        header, body = self._read_frame()
        reply = '%s\n%s' % (header.get('reply-text', ''), body)
        if '+OK' not in reply:
            raise ConnectionError(_('FreeSWITCH ESL authentication failed.'))
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.socket:
            self.socket.close()
        self.socket = None

    def _receive_until(self, marker):
        while marker not in self.buffer:
            chunk = self.socket.recv(8192)
            if not chunk:
                raise ConnectionError(_('FreeSWITCH closed the ESL connection.'))
            self.buffer += chunk

    def _read_frame(self):
        # ESL normally uses LF-LF, but CRLF-CRLF is accepted as well.
        while b'\n\n' not in self.buffer and b'\r\n\r\n' not in self.buffer:
            chunk = self.socket.recv(8192)
            if not chunk:
                raise ConnectionError(_('FreeSWITCH returned an incomplete ESL response.'))
            self.buffer += chunk

        if b'\r\n\r\n' in self.buffer and (
            b'\n\n' not in self.buffer
            or self.buffer.index(b'\r\n\r\n') < self.buffer.index(b'\n\n')
        ):
            raw_header, self.buffer = self.buffer.split(b'\r\n\r\n', 1)
        else:
            raw_header, self.buffer = self.buffer.split(b'\n\n', 1)

        header = {}
        for line in raw_header.decode(errors='replace').replace('\r', '').split('\n'):
            if ':' in line:
                key, value = line.split(':', 1)
                header[key.strip().lower()] = value.strip()

        content_length = int(header.get('content-length') or 0)
        while len(self.buffer) < content_length:
            chunk = self.socket.recv(8192)
            if not chunk:
                raise ConnectionError(_('FreeSWITCH returned a truncated ESL response.'))
            self.buffer += chunk
        body = self.buffer[:content_length]
        self.buffer = self.buffer[content_length:]
        return header, body.decode(errors='replace').strip()

    def api(self, command):
        self.socket.sendall(('api %s\n\n' % command).encode())
        _header, body = self._read_frame()
        return body


class AiCallTransferService(models.AbstractModel):
    _name = 'ai.call.transfer.service'
    _description = 'AI Active Call Transfer via FreeSWITCH ESL'

    @api.model
    def _settings(self):
        settings = self.env['fusionpbx.settings'].sudo().search([], limit=1)
        if not settings:
            return None, _('Call Center FusionPBX settings were not found.')
        if not (settings.esl_host or '').strip():
            return None, _('FreeSWITCH ESL host is not configured in Call Center settings.')
        return settings, None

    @api.model
    def _channel_rows(self, client):
        response = client.api('show channels as json')
        if response.startswith('-ERR'):
            raise RuntimeError(response)
        try:
            payload = json.loads(response)
        except json.JSONDecodeError as error:
            raise RuntimeError(_('FreeSWITCH returned invalid channel JSON.')) from error
        rows = payload.get('rows', []) if isinstance(payload, dict) else payload
        return rows if isinstance(rows, list) else []

    @staticmethod
    def _digits(value):
        return re.sub(r'\D', '', str(value or ''))

    @api.model
    def _resolve_uuid(self, rows, call_uuid=None, source_extension=None, caller_number=None):
        if call_uuid:
            if not _UUID_RE.fullmatch(str(call_uuid).strip()):
                return None, _('The call UUID format is invalid.'), []
            requested = str(call_uuid).lower().strip()
            matches = [
                row for row in rows
                if requested in {
                    str(row.get(key) or '').lower()
                    for key in ('uuid', 'call_uuid', 'channel_call_uuid')
                }
            ]
            if not matches:
                return None, _('The supplied UUID is not present in active channels.'), []
            return requested, None, matches

        source = self._digits(source_extension).lstrip('0')
        caller = self._digits(caller_number)
        if not source and not caller:
            return None, _(
                'Provide call_uuid, source_extension, or caller_number to identify the active call.'
            ), []

        matches = []
        for row in rows:
            searchable = ' '.join(
                str(row.get(key) or '')
                for key in (
                    'name', 'cid_num', 'cid_name', 'dest', 'presence_id',
                    'presence_data', 'application', 'application_data',
                    'uuid', 'call_uuid', 'channel_call_uuid',
                )
            )
            searchable_digits = self._digits(searchable)
            source_match = bool(source) and bool(re.search(
                r'(^|\D)0*%s(\D|$)' % re.escape(source), searchable,
            ))
            caller_match = bool(caller) and (
                caller in searchable_digits
                or (len(caller) >= 10 and caller[-10:] in searchable_digits)
            )
            if (source and caller and source_match and caller_match) or (
                source and not caller and source_match
            ) or (caller and not source and caller_match):
                matches.append(row)

        uuids = []
        for row in matches:
            value = row.get('uuid') or row.get('channel_call_uuid') or row.get('call_uuid')
            if value and _UUID_RE.fullmatch(str(value).strip()) and value not in uuids:
                uuids.append(str(value).strip())
        if not uuids:
            return None, _('No matching active FreeSWITCH channel was found.'), matches
        if len(uuids) > 1:
            # Prefer the a-leg (direction=inbound or role=originate)
            for row in matches:
                direction = str(row.get('direction') or row.get('call_direction') or '').lower()
                role = str(row.get('channel_role') or '').lower()
                if direction == 'inbound' or role == 'originate':
                    value = row.get('uuid') or row.get('channel_call_uuid') or row.get('call_uuid')
                    if value and _UUID_RE.fullmatch(str(value).strip()):
                        _logger.debug(
                            'Multiple channels matched — selected a-leg uuid=%s direction=%s',
                            value, direction,
                        )
                        return str(value).strip(), None, matches
            # Fallback: pick the oldest channel (lowest uuid lexicographically is usually first)
            _logger.warning(
                'Multiple channels matched and no clear a-leg found — picking first uuid=%s',
                uuids[0],
            )
            return uuids[0], None, matches

    @api.model
    def transfer_active_call(
        self,
        destination_extension,
        call_uuid=None,
        source_extension=None,
        caller_number=None,
    ):
        """Transfer one uniquely identified active call to an internal extension."""
        destination = self._digits(destination_extension)
        if not _EXTENSION_RE.fullmatch(destination):
            return {
                'status': 'error',
                'message': _('Destination must be a 2 to 10 digit internal extension.'),
            }

        settings, error = self._settings()
        if error:
            return {'status': 'error', 'message': error}

        context = (settings.esl_transfer_context or 'default').strip()
        if not _CONTEXT_RE.fullmatch(context):
            return {
                'status': 'error',
                'message': _('Transfer dialplan context in Call Center settings is invalid.'),
            }

        host = settings.esl_host.strip()
        port = int(settings.esl_port or 8021)
        password = settings.esl_password or 'ClueCon'
        try:
            with FreeSwitchESLClient(host, port, password) as client:
                rows = self._channel_rows(client)
                resolved_uuid, resolution_error, _matches = self._resolve_uuid(
                    rows,
                    call_uuid=call_uuid,
                    source_extension=source_extension,
                    caller_number=caller_number,
                )
                if resolution_error:
                    return {
                        'status': 'error',
                        'message': resolution_error,
                        'active_channel_count': len(rows),
                    }

                response = client.api(
                    'uuid_transfer %s %s XML %s'
                    % (resolved_uuid, destination, context)
                )
                if not response.startswith('+OK'):
                    _logger.warning(
                        'FreeSWITCH transfer failed uuid=%s destination=%s response=%s',
                        resolved_uuid, destination, response,
                    )
                    return {
                        'status': 'error',
                        'message': response or _('FreeSWITCH did not confirm the transfer.'),
                    }

            _logger.debug(
                'Active call transferred via ESL uuid=%s destination=%s context=%s',
                resolved_uuid, destination, context,
            )
            return {
                'status': 'ok',
                'message': 'The active call was transferred successfully.',
                'call_uuid': resolved_uuid,
                'destination_extension': destination,
                'dialplan_context': context,
            }
        except (ConnectionError, OSError, RuntimeError, socket.timeout) as error:
            _logger.exception(
                'ESL call transfer failed host=%s port=%s destination=%s',
                host, port, destination,
            )
            return {
                'status': 'error',
                'message': _('Could not transfer the call through FreeSWITCH ESL: %s') % error,
            }
