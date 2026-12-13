"""Web arayüzünü başlatır: python -m eventmate.web

Yalnızca bu bilgisayardan erişilebilir (127.0.0.1:8000).
"""

import uvicorn

from eventmate.agent.llm import GeminiLLM, LLMError
from eventmate.web.app import create_app

HOST = "127.0.0.1"
PORT = 8000


def main() -> None:
    try:
        llm = GeminiLLM.from_env()
    except LLMError as exc:
        print(exc.user_message)
        return
    print(f"EventMate web arayüzü: http://{HOST}:{PORT}  (kapatmak için Ctrl+C)")
    uvicorn.run(create_app(llm), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
