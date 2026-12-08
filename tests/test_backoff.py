"""The delay before trying again: the link, the audio connection and the microphone."""

from nestor_satellite.backoff import Backoff


def test_it_doubles_after_each_failure_up_to_the_longest_and_starts_over_once_it_works() -> None:
    backoff = Backoff((0.5, 3.0))
    assert [backoff.next() for _ in range(5)] == [0.5, 1.0, 2.0, 3.0, 3.0]
    backoff.reset()
    assert backoff.next() == 0.5
