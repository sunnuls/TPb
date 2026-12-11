"""Exercise the actual local-only webview page without any phone processes."""
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.main import Api, UI
import webview


def main() -> int:
    api = Api(local_only=True)
    window = webview.create_window("Local simulation UI check", str(UI), js_api=api,
                                   hidden=True, width=1400, height=900)
    result = {"ok": False}

    def check():
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if window.evaluate_js("typeof api !== 'undefined' && !!api"):
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("pywebview API was not initialized")
            window.evaluate_js("document.getElementById('sim-hands').value = '1'; document.getElementById('sim-start').click();")
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                status = api.simulation_status()
                if status["state"] == "completed":
                    break
                if status["state"] == "error":
                    raise RuntimeError(status["error"])
                time.sleep(0.2)
            else:
                raise RuntimeError("UI-triggered session did not finish")
            time.sleep(1.5)  # allow the actual UI polling timer to render completion
            rendered = window.evaluate_js("""({
                panelVisible: !document.getElementById('simulation-panel').hidden,
                phonesHidden: document.getElementById('grid').style.display === 'none',
                players: document.querySelectorAll('#simulation-players .sim-player').length,
                summary: document.getElementById('simulation-summary').textContent,
                plan: document.getElementById('simulation-plan').textContent,
                logApplied: document.getElementById('simulation-log').textContent.includes('ACTION_APPLIED')
            })""")
            assert rendered["panelVisible"] and rendered["phonesHidden"]
            assert rendered["players"] == 3 and rendered["logApplied"]
            assert "Завершена" in rendered["summary"]
            assert api.phones is None and not api.runner._bots
            print(rendered)
            print("Local-only webview UI: PASS")
            result["ok"] = True
        except Exception as exc:
            print(f"Local-only webview UI: FAIL: {exc}", file=sys.stderr)
        finally:
            api.runner.stop_all()
            window.destroy()

    webview.start(check)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
