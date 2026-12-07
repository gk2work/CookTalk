import os

from sarvamai import SarvamAI
from sarvamai.core.api_error import ApiError


def main() -> None:
    client = SarvamAI(api_subscription_key=os.environ["SARVAM_API_KEY"])
    try:
        response = client.chat.completions(
            model="sarvam-105b-conversations",
            messages=[{"role": "user", "content": "What is the capital of India?"}],
            max_tokens=32,
            request_options={"max_retries": 0},
        )
    except ApiError as error:
        raise SystemExit(f"Sarvam API returned HTTP {error.status_code}.") from None
    print(response.choices[0].message.content)


if __name__ == "__main__":
    main()
