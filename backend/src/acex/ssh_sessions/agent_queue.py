"""The job of a session on the queue of an agent, and the agent's answer.

The agent listens on `sessions.<agent id>` in a vhost of its own. A job is one JSON message with the session id and the
certificate, sent on the default exchange with `reply_to` (a queue made for this one request) and `correlation_id` (the
session id). The agent checks the certificate, registers the session with the broker and answers on `reply_to` with
`ready`, or with `refused` and a code.
"""

import json
import logging
import time

from acex.settings.ssh_sessions import SshSessionBrokerSettings
from acex.ssh_sessions.errors import SshSessionError
from amqp.exceptions import AccessRefused, AMQPError, NotFound
from kombu import Connection, Consumer, Producer, Queue
from kombu.exceptions import ChannelError, OperationalError

logger = logging.getLogger("acex.ssh_sessions")

CONNECT_TIMEOUT = 10

#: What the agent says when it refuses a session, and what that means for the person.
REFUSALS = {
    "busy": (503, "the agent carries as many sessions as it may"),
    "bad-job": (502, "the agent could not read the job"),
    "bad-certificate": (502, "the agent could not read the certificate"),
    "untrusted": (502, "the agent does not trust the CA that signed the certificate"),
    "expired": (502, "the certificate had expired when the agent got it"),
    "lifetime": (
        502,
        "the certificate lasts longer than the agent allows: shorten ACEX_SSH_SESSIONS_CERTIFICATE_TTL_SECONDS",
    ),
    "principal": (502, "the agent did not take the principal of the certificate"),
    "target": (502, "the agent did not take the address of the device in the certificate"),
    "replay": (502, "the agent has seen this session before"),
    "broker": (502, "the agent could not reach the broker to register the session"),
}


def queue_name(agent_id: str) -> str:
    return f"sessions.{agent_id}"


def ask_agent(
    broker: SshSessionBrokerSettings,
    agent_id: str,
    session_id: str,
    certificate: str,
    timeout: float,
    reply_prefix: str = "acex.reply",
) -> dict:
    """Put the job on the queue of the agent and wait for its answer on the queue `<reply_prefix>.<session id>`. Blocks,
    so a caller in an event loop runs it in a thread. Gives the answer of an agent that is ready."""
    name = queue_name(agent_id)
    reply_name = f"{reply_prefix}.{session_id}"
    body = json.dumps({"session_id": session_id, "certificate": certificate})
    answers: list[dict] = []

    def keep(payload) -> None:
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode()
        if isinstance(payload, str):
            payload = json.loads(payload)
        if isinstance(payload, dict) and payload.get("session_id") == session_id:
            answers.append(payload)

    def on_message(payload, message) -> None:
        try:
            keep(payload)
        except ValueError:
            logger.warning("[ssh] an answer of an agent was not JSON and was left out")
        message.ack()

    def on_undecodable(message, exc) -> None:
        try:
            keep(message.body)
        except ValueError:
            logger.warning("[ssh] an answer of an agent was not JSON and was left out")
        message.ack()

    try:
        with Connection(broker.url, ssl=broker.ssl_options, connect_timeout=CONNECT_TIMEOUT) as connection:
            channel = connection.channel()
            try:
                channel.queue_declare(queue=name, passive=True)
            except AccessRefused:
                # A subclass of ChannelError, so it has to be caught first.
                logger.info(f"[ssh] the login of ACEX may not look at {name}; sending the job without looking")
            except (NotFound, ChannelError) as exc:
                raise SshSessionError(
                    503, f"No agent has made the queue {name}, so none is listening for the site of this node"
                ) from exc
            channel = connection.channel()
            reply = Queue(reply_name, exclusive=True, auto_delete=True, durable=False)
            with Consumer(
                channel,
                queues=[reply],
                callbacks=[on_message],
                accept=["json", "application/data", "text/plain"],
                on_decode_error=on_undecodable,
            ):
                Producer(channel).publish(
                    body,
                    exchange="",
                    routing_key=name,
                    reply_to=reply_name,
                    correlation_id=session_id,
                    content_type="application/json",
                    content_encoding="utf-8",
                    expiration=timeout,
                )
                deadline = time.monotonic() + timeout
                while not answers:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise SshSessionError(
                            504, f"The agent {agent_id} did not answer within {int(timeout)} s: is it connected?"
                        )
                    try:
                        connection.drain_events(timeout=min(remaining, 1.0))
                    except TimeoutError:
                        continue
    except AccessRefused as exc:
        logger.warning(f"[ssh] the broker of the agents refused the login of ACEX: {exc}")
        raise SshSessionError(
            502,
            f"The login of ACEX on the message broker of the agents may not make the queue {reply_name} or put a job "
            f"on {name}. Allow it, or name the queue of the answer with ACEX_SSH_SESSIONS_REPLY_QUEUE_PREFIX",
        ) from exc
    except ChannelError as exc:
        logger.warning(f"[ssh] the broker of the agents refused: {exc}")
        raise SshSessionError(502, f"The message broker of the agents refused: {exc}") from exc
    except AMQPError as exc:
        # What is left of them are the errors of the connection itself: a vhost that does not exist or that the login
        # may not use (NOT_ALLOWED when it opens), a broker that was stopped.
        logger.warning(f"[ssh] the broker of the agents refused the connection: {exc}")
        raise SshSessionError(
            502,
            f"The message broker of the agents refused the connection: {exc}. "
            f"Check that the vhost {broker.vhost} exists and that the login of ACEX may use it",
        ) from exc
    except (OperationalError, OSError) as exc:
        logger.warning(f"[ssh] the broker of the agents could not be used: {exc}")
        raise SshSessionError(502, "The message broker of the agents could not be reached") from exc

    answer = answers[0]
    if answer.get("status") == "ready":
        return answer
    reason = str(answer.get("reason") or "unknown")
    status, meaning = REFUSALS.get(reason, (502, f"the agent refused with {reason}"))
    raise SshSessionError(status, f"The agent {agent_id} refused the session ({reason}): {meaning}")
