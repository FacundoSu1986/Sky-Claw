"""El observador consume sus duplicados incluso si el primer cierre falla."""

import threading
from unittest.mock import Mock, call

from scripts.validation.joblist_integral.native_fault import NativeFaultProbe


def test_aborto_del_observador_no_reintenta_valores_consumidos():
    probe = NativeFaultProbe.__new__(NativeFaultProbe)
    probe.state = {"finished": False, "fixture_cleanup": False}
    probe._root, probe._job = 701, 801
    probe.done = threading.Event()
    probe.close = Mock(side_effect=[False, True])
    probe.terminate = Mock(return_value=True)
    probe.wait = Mock(return_value=0)
    probe.write = Mock()

    probe.abort("fallo sintético del arnés")
    probe.abort("repetición sin ownership")

    assert probe.close.call_args_list == [call(701), call(801)]
    assert probe._root is None and probe._job is None
    assert probe.state["_root_closed"] is False
    assert probe.state["_job_closed"] is True
    assert probe.state["fixture_cleanup"] is True
    assert probe.done.is_set()
