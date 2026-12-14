"""
Windows 系统原生 TTS 发音模块（线程安全 COM 初始化版）
"""
import threading
import pythoncom
import win32com.client


def speak_word(text: str):
    """异步朗读单词或文本，在工作线程正确初始化/释放 COM，防止闪退"""
    if not text or not text.strip():
        return

    def _speak():
        pythoncom.CoInitialize()
        try:
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            speaker.Speak(text.strip()[:400])
        except Exception:
            pass
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    threading.Thread(target=_speak, daemon=True, name="trans-TTS").start()
