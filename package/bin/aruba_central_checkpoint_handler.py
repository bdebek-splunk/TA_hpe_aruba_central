"""Input REST handlers.

ArubaCentralInputHandler checks that the account of an input exists (all inputs).
ArubaCentralCheckpointInputHandler also removes the KV Store checkpoint when an input is deleted
(inputs that keep one: AP Throughput, Site Health and Alerts)."""

from solnlib import conf_manager, log
from splunktaucclib.rest_handler.admin_external import AdminExternalHandler
from splunktaucclib.rest_handler.error import RestError

from aruba_central_common import ACCOUNT_CONF, ADDON_NAME, checkpoint_key, get_checkpointer


class ArubaCentralInputHandler(AdminExternalHandler):
    def __init__(self, *args, **kwargs):
        AdminExternalHandler.__init__(self, *args, **kwargs)

    def _check_account(self):
        """Refuse an input whose account does not exist. The UI only offers existing accounts,
        but a REST call can send any name; the input would then fail on every run."""
        account = (self.payload.get("account") or "").strip()
        if not account:
            return
        try:
            # stanza_exist() does not decrypt the stanza, so the client secret is not read.
            # get() would, and fails without the account conf's credential realm.
            exists = conf_manager.ConfManager(self.getSessionKey(), ADDON_NAME).get_conf(
                ACCOUNT_CONF).stanza_exist(account)
        except conf_manager.ConfManagerException:  # no account conf yet
            exists = False
        if not exists:
            raise RestError(400, "Account '%s' does not exist. Create it under Configuration > Account."
                            % account)

    def handleList(self, confInfo):
        AdminExternalHandler.handleList(self, confInfo)

    def handleEdit(self, confInfo):
        self._check_account()
        AdminExternalHandler.handleEdit(self, confInfo)

    def handleCreate(self, confInfo):
        self._check_account()
        AdminExternalHandler.handleCreate(self, confInfo)


class ArubaCentralCheckpointInputHandler(ArubaCentralInputHandler):
    def handleRemove(self, confInfo):
        input_type = self.handler.get_endpoint().input_type
        key = checkpoint_key(input_type, self.callerArgs.id)
        AdminExternalHandler.handleRemove(self, confInfo)
        try:
            get_checkpointer(self.getSessionKey()).delete(key)
        except Exception as exc:
            log.Logs().get_logger("%s_checkpoint" % ADDON_NAME.lower()).warning(
                "action=checkpoint_delete_failed key=%s error=%s", key, type(exc).__name__)
