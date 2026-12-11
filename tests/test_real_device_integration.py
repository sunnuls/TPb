from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import pytest
from launcher.bot_instance import BotInstance
from launcher.models.account import Account
from bridge.timing.human_timing import DecisionComplexity


def test_backend_lifecycle():
    account = Account()
    account.serial = 'one'
    bot = BotInstance(account=account)
    first, second = Mock(serial='one'), Mock(serial='two')
    with patch('launcher.bot_instance.RealDeviceBackend', side_effect=[first, second]) as factory:
        assert bot._get_emulator_backend() is first
        assert bot._get_emulator_backend() is first
        first.start.assert_called_once()
        factory.assert_called_once_with(serial='one')
        account.serial = 'two'
        assert bot._get_emulator_backend() is second
        first.stop.assert_called_once()
        bot.stop()
        second.stop.assert_called_once()
        assert bot._backend is None


def test_failed_start():
    account = Account()
    account.serial = 'phone'
    bot = BotInstance(account=account)
    backend = Mock()
    backend.start.side_effect = RuntimeError('offline')
    with patch('launcher.bot_instance.RealDeviceBackend', return_value=backend):
        with pytest.raises(RuntimeError):
            bot._get_emulator_backend()
    backend.stop.assert_called_once()
    assert bot._backend is None


def test_desktop():
    with patch('launcher.bot_instance.RealDeviceBackend') as factory:
        assert BotInstance(account=Account())._get_emulator_backend() is None
        factory.assert_not_called()


def test_delay_and_stop():
    bot = BotInstance(account=Account())
    bot._running = bot._live_mode = True
    state = SimpleNamespace(pot=100, big_blind=2, board_cards=['a'] * 5)
    with patch('launcher.bot_instance.get_human_delay', return_value=0) as delay, patch(
        'launcher.bot_instance.asyncio.sleep', new_callable=AsyncMock,
        side_effect=lambda _: setattr(bot, '_running', False)
    ):
        # The only await is mocked; advance without any OS event-loop resources.
        with pytest.raises(StopIteration) as result:
            bot._wait_device_action(state).send(None)
        assert result.value.value is False
    delay.assert_called_once_with(DecisionComplexity.MEDIUM, pot_size_bb=50, is_river=True)


def test_serial_roundtrip():
    account = Account()
    account.serial = 'phone'
    assert Account.from_dict(account.to_dict()).serial == 'phone'


def test_capture_adapter():
    from bridge.emulator.real_device_backend import RealDeviceBackend
    with patch('bridge.emulator.real_device_backend.ScrcpyBackend') as capture, \
         patch('bridge.emulator.real_device_backend.MinitouchBackend'):
        backend = RealDeviceBackend('phone')
        backend.start()
        assert backend.capture() is capture.return_value.get_frame.return_value
        backend.stop()
        capture.return_value.start.assert_called_once()
        capture.return_value.stop.assert_called_once()


@pytest.mark.parametrize("serial,qemu,expected_real", [
    ("USB123", "0", True),
    ("192.168.1.10:5555", "", True),
    ("192.168.1.10:5555", "1", False),
    ("offline", None, False),
    ("emulator-5554", "0", False),
])
def test_factory_device_type(serial, qemu, expected_real):
    from launcher.emulator_manager import EmulatorManager, EmulatorInstance
    with patch.object(EmulatorManager, "_load"), \
         patch("launcher.emulator_manager.ADBBackend") as adb, \
         patch("launcher.emulator_manager.RealDeviceBackend") as real:
        adb.return_value._adb_shell.return_value = qemu
        manager = EmulatorManager()
        manager.instances["bot"] = EmulatorInstance(bot_id="bot", serial=serial)
        backend = manager.get_backend("bot")
        assert backend is (real.return_value if expected_real else adb.return_value)
        assert manager.get_backend("bot") is backend
        manager.stop()
        if expected_real:
            real.return_value.stop.assert_called_once()
