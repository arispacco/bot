import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

import discord

from bot import constants
from bot.converters import Expiry
from bot.exts.utils import reminders
from tests import helpers


class RemindMeMenuTests(unittest.IsolatedAsyncioTestCase):
    """Tests for the Remind me message context menu."""

    def setUp(self):
        self.bot = helpers.MockBot()
        self.cog = reminders.Reminders(self.bot)
        self.message = helpers.MockMessage(content="Remember this", jump_url="https://discord.com/channels/1/2/3")

    def test_menu_is_guild_only_message_menu(self):
        menu = self.cog.remind_me_menu
        self.assertEqual(menu.type, discord.AppCommandType.message)
        self.assertTrue(menu.guild_only)

    async def test_menu_opens_modal_after_gating(self):
        interaction, ctx = helpers.make_menu_interaction(self.cog.remind_group.get_command("new"))
        interaction.response.send_modal = mock.AsyncMock()

        with mock.patch.object(reminders, "authorise_command", mock.AsyncMock(return_value=ctx)) as authorise:
            await self.cog._remind_me_menu_callback(interaction, self.message)

        authorise.assert_awaited_once_with(interaction, "remind new")
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, reminders.RemindMeModal)

    async def test_menu_denied_does_not_open_modal(self):
        interaction = helpers.MockInteraction()
        interaction.response.send_modal = mock.AsyncMock()

        with (
            mock.patch.object(reminders, "authorise_command", mock.AsyncMock(side_effect=ValueError)),
            self.assertRaises(ValueError),
        ):
            await self.cog._remind_me_menu_callback(interaction, self.message)

        interaction.response.send_modal.assert_not_called()

    async def _submit(self, duration: str) -> tuple[mock.Mock, helpers.MockInteraction]:
        ctx = helpers.MockContext()
        ctx.defer = mock.AsyncMock()
        modal = reminders.RemindMeModal(self.cog, ctx, self.message)
        modal.duration._value = duration
        modal_interaction = helpers.MockInteraction()
        modal_interaction.response = mock.Mock(send_message=mock.AsyncMock())
        self.cog.create_reminder = mock.AsyncMock()
        await modal.on_submit(modal_interaction)
        return ctx, modal_interaction

    async def test_invalid_duration_is_rejected_ephemerally(self):
        _, interaction = await self._submit("not a duration")

        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.cog.create_reminder.assert_not_called()

    async def test_valid_duration_creates_reminder_for_the_message(self):
        ctx, interaction = await self._submit("3d")

        self.assertIs(ctx.interaction, interaction)
        self.cog.create_reminder.assert_awaited_once_with(
            ctx,
            mentions=[],
            expiration=mock.ANY,
            content="Remember this",
            jump_url="https://discord.com/channels/1/2/3",
        )

    async def test_iso_timestamp_creates_reminder_for_the_message(self):
        ctx, _ = await self._submit("2030-01-01T08:00")

        expiration = self.cog.create_reminder.await_args.kwargs["expiration"]
        self.assertEqual(datetime(2030, 1, 1, 8, 0, tzinfo=UTC), expiration)
        self.cog.create_reminder.assert_awaited_once_with(
            ctx,
            mentions=[],
            expiration=expiration,
            content="Remember this",
            jump_url="https://discord.com/channels/1/2/3",
        )

    async def test_iso_timestamp_with_offset_is_converted_to_utc(self):
        await self._submit("2030-01-01T08:00:00+01:00")

        expiration = self.cog.create_reminder.await_args.kwargs["expiration"]
        self.assertEqual(datetime(2030, 1, 1, 7, 0, tzinfo=UTC), expiration)

    async def test_past_iso_timestamp_is_rejected_ephemerally(self):
        _, interaction = await self._submit("2020-01-01T08:00")

        interaction.response.send_message.assert_awaited_once_with(
            ":x: Provided timestamp is in the past.",
            ephemeral=True,
        )
        self.cog.create_reminder.assert_not_called()

    async def test_non_staff_outside_whitelisted_channel_is_denied(self):
        """The creation logic shared with the command denies members outside the allowed channels."""
        self.bot.api_client.post = mock.AsyncMock()
        ctx = helpers.MockContext(channel=helpers.MockTextChannel(id=42))
        ctx.author.roles = []

        with mock.patch.object(reminders, "send_denial", mock.AsyncMock()) as send_denial:
            await reminders.Reminders.create_reminder(
                self.cog, ctx, [], mock.Mock(), "content", "https://discord.com/channels/1/2/3"
            )

        send_denial.assert_awaited_once()
        self.bot.api_client.post.assert_not_called()

    async def test_staff_can_create_reminder_anywhere(self):
        self.bot.api_client.post = mock.AsyncMock(return_value={"id": 1})
        ctx = helpers.MockContext(channel=helpers.MockTextChannel(id=42))
        ctx.author.roles = [helpers.MockRole(id=constants.Roles.helpers)]
        self.cog._send_confirmation = mock.AsyncMock()
        self.cog.schedule_reminder = mock.Mock()
        expiration = datetime.now(UTC) + timedelta(days=1)

        with mock.patch.object(reminders, "OptInReminderMentionView", mock.Mock(return_value=mock.AsyncMock())):
            await reminders.Reminders.create_reminder(
                self.cog, ctx, [], expiration, "content", "https://discord.com/channels/1/2/3"
            )

        sent = self.bot.api_client.post.await_args.kwargs["json"]
        self.assertEqual(sent["jump_url"], "https://discord.com/channels/1/2/3")
        self.assertEqual(sent["content"], "content")


class ReminderExpiryConverterTests(unittest.TestCase):
    """Tests that reminder create and edit commands accept an end time."""

    def setUp(self):
        self.cog = reminders.Reminders(helpers.MockBot())

    def test_create_and_edit_commands_use_expiry_converter(self):
        commands_to_check = (
            self.cog.remind_group,
            self.cog.remind_group.get_command("new"),
            self.cog.remind_group.get_command("edit").get_command("duration"),
            self.cog.remind_group.get_command("edit-duration"),
        )
        for command in commands_to_check:
            with self.subTest(command=command.qualified_name):
                self.assertIs(command.params["expiration"].converter, Expiry)
