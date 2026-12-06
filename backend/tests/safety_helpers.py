async def identify(router, name="Priya Devi", card="4471"):
    text = f"{name} MCP {card}"
    router.on_user_text(text)
    result = await router.call("get_beneficiary_history", {"query": text})
    assert result["ok"] and result["identity_verified"], result
    router.on_turn_complete()
    return result


async def complete_readback(router):
    result = await router.call("begin_readback", {})
    assert result["ok"], result
    router.on_agent_text(result["text"])
    router.on_agent_audio()
    router.on_turn_complete()
    assert router.state()["confirmation_state"] == "awaiting_confirmation"
    return result
