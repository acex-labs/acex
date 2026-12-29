"""The AI's system prompts, in layers: what ACE-X is (devkit's Knowledge, the one source of the domain), what the
installation says about itself, then the task's own."""

from acex.ai_ops.prompts import Prompts
from acex.ai_ops.settings import ANALYSIS_PROMPTS, ASSISTANT_PROMPTS
from acex_devkit.knowledge import Knowledge


class TestTheChat:
    def should_say_what_ace_x_is_first_and_who_the_assistant_is_last(self):
        assert Prompts().chat() == [*Knowledge.platform(), *ASSISTANT_PROMPTS]

    def should_put_the_installation_between_them(self):
        prompts = Prompts(lambda: "Sites are named after the airport nearest to them.").chat()
        platform = len(Knowledge.platform())
        assert prompts[:platform] == Knowledge.platform()
        assert prompts[platform].startswith("ABOUT THIS INSTALLATION")
        assert prompts[platform].endswith("Sites are named after the airport nearest to them.")
        assert prompts[platform + 1 :] == ASSISTANT_PROMPTS

    def should_leave_out_an_installation_prompt_that_says_nothing(self):
        assert Prompts(lambda: "  \n").chat() == Prompts(lambda: None).chat() == Prompts().chat()

    def should_read_the_installation_prompt_each_time(self):
        said = ["first"]
        prompts = Prompts(lambda: said[0])
        assert prompts.chat()[len(Knowledge.platform())].endswith("first")
        said[0] = "second"
        assert prompts.chat()[len(Knowledge.platform())].endswith("second")

    def should_take_an_integrators_assistant_but_still_say_what_ace_x_is(self):
        assert Prompts(assistant=["You are Bob."]).chat() == [*Knowledge.platform(), "You are Bob."]


class TestTheAnalysis:
    def should_frame_the_change_after_what_ace_x_is(self):
        assert Prompts().analysis() == [*Knowledge.platform(), Knowledge.analysis(), *ANALYSIS_PROMPTS]

    def should_be_told_about_the_installation_too(self):
        assert any(p.startswith("ABOUT THIS INSTALLATION") for p in Prompts(lambda: "x").analysis())


def test_nothing_in_the_tasks_own_prompts_restates_the_vocabulary():
    # The vocabulary is devkit's; a copy here is how the descriptions drifted apart before.
    for prompt in [*ASSISTANT_PROMPTS, *ANALYSIS_PROMPTS]:
        assert "OBSERVED" not in prompt and "acex://glossary" not in prompt
