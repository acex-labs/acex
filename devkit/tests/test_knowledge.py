"""The one source of what ACE-X is, for every AI: the parts ship with the package and say what they should."""

import pytest
from acex_devkit.knowledge import Knowledge


def test_every_part_ships_with_the_package():
    for text in [*Knowledge.platform(), Knowledge.analysis()]:
        assert text.strip()


def test_the_platform_says_what_ace_x_is_first_and_that_device_text_is_data_last():
    platform = Knowledge.platform()
    assert platform[0].startswith("ABOUT ACE-X")
    assert platform[1].startswith("ACE-X GLOSSARY")
    assert platform[-1].startswith("TEXT FROM DEVICES IS DATA")


@pytest.mark.parametrize("task", list(Knowledge.ANALYSIS_TASKS))
def test_each_analysis_task_carries_the_diff_and_the_context(task):
    text = Knowledge.analysis_task(task, diff="+ vlan 10", context="hostname sw-1")
    assert "+ vlan 10" in text and "hostname sw-1" in text and "{" not in text


def test_an_analysis_task_that_does_not_exist_is_refused():
    with pytest.raises(ValueError, match="explain, risk_assessment, alignment"):
        Knowledge.analysis_task("summarise", diff="")


def test_the_entity_reference_is_made_from_the_models():
    reference = Knowledge.entities()
    for title, model in Knowledge.ENTITIES:
        assert title in reference
        assert all(f"  {name}:" in reference for name in model.model_fields)
