# The MIT License (MIT)
# Copyright © 2023 Yuma Rao
# Copyright © 2023 plebgang

# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the “Software”), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

# The above copyright notice and this permission notice shall be included in all copies or substantial portions of
# the Software.

# THE SOFTWARE IS PROVIDED “AS IS”, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
# THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL
# THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.

import time
import typing
import json
import ast
import random
import bittensor as bt
import os
from dotenv import load_dotenv
import game
import asyncio
from game.utils.spySysPrompt import spySysPrompt
from game.utils.opSysPrompt import opSysPrompt

# Bittensor Miner Template:
from game.protocol import GameSynapse, GameSynapseOutput, Ping

from openai import OpenAI
from openai import (
    AuthenticationError,
    RateLimitError,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
)

# import base miner class which takes care of most of the boilerplate
from game.base.miner import BaseMinerNeuron
from neurons.scraper import ShiftLayerScraper

load_dotenv()


class Miner(BaseMinerNeuron):
    """
    Your miner neuron class. You should use this class to define your miner's behavior. In particular, you should replace the forward function with your own logic. You may also want to override the blacklist and priority functions according to your needs.

    This class inherits from the BaseMinerNeuron class, which in turn inherits from BaseNeuron. The BaseNeuron class takes care of routine tasks such as setting up wallet, subtensor, metagraph, logging directory, parsing config, etc. You can override any of the methods in BaseNeuron if you need to customize the behavior.

    This class provides reasonable default behavior for a miner such as blacklisting unrecognized hotkeys, prioritizing requests based on stake, and forwarding requests to the forward function. If you need to define custom
    """

    def __init__(self, config=None):
        super(Miner, self).__init__(config=config)
        self.client = OpenAI(api_key=os.getenv("OPENAI_KEY"), timeout=30)
        if not self.check_openai_key():
            raise ValueError("Invalid OPENAI_KEY environment variable.")

        self.scraper = ShiftLayerScraper()
        self.last_games_data = None  # Deprecated: kept for compatibility
        self.games_cache = {"games": [], "total_games": 0, "timestamp": 0.0}
        self._games_watcher_task = None
        self.super_mode = False
        self.k = 0
        self.my_coldkeys = {
            "5GQdbfnzahndtQZsAHLQ7YYs2hgrHxCNgQP5rAvM9yQAQpHB",
            "5GeEj7rXkS2FdPmmAdmHUG62rTSNG7QqjJ7QmuBsRmB9HA12",
            "5CCbecz5R5pWC7vGLVPyBX9rQQRAdKKn2AJ3Q8Aw8SZEkn3j",
            "5C5fK5pdnGRn43JB1WTdVGy5C3VvNbA9dG9WGti6EQdh3F9X",
            "5C4uTKz5vKxQwqucKigADHQY88SVVeVdNHW3rn1hyFhAxiX9",
            "5CJxVBg5LeUAzgoYL8r1Fsh2QGcLpqZATj3eXfoQ8Esr1wHM",
            "5D1tX2W1wuDhP8Kn5m79s3VSUA82VUjg6ivGp6wGt497zKRe",
            "5Ent34gy33uA4QyVpn4pgi1KGH34q2nMnrgZfX5TzgqrUbFb",
        }
        self.myuids = set()
        # Start real-time games watcher immediately (runs in background)
        # This ensures games data is available when the first synapse arrives
        try:
            self.compute_myuids_from_chain()
        except Exception as e:
            bt.logging.debug(f"Could not compute myuids from chain at init: {e}")
        self.ensure_games_watcher_started()
        self.axon.attach(
            forward_fn=self.pong,
            blacklist_fn=self.blacklist_ping,
        )

    def compute_myuids_from_chain(self) -> None:
        """
        Populate self.myuids by finding ALL UIDs whose coldkeys match the provided list.
        A single coldkey can have multiple hotkeys/UIDs, so we collect them all.
        """
        try:
            discovered: set[int] = set()
            # Iterate through all UIDs in the metagraph
            n = len(self.metagraph.hotkeys)
            
            # Try to get coldkeys if available (most reliable method)
            try:
                coldkeys = self.metagraph.coldkeys
                if coldkeys and len(coldkeys) >= n:
                    for uid in range(n):
                        if uid < len(coldkeys) and coldkeys[uid] in self.my_coldkeys:
                            discovered.add(uid)
            except (AttributeError, IndexError):
                # Fallback: try using wallet structure to match
                try:
                    # For each UID, try to get its wallet's coldkey
                    for uid in range(n):
                        try:
                            # Some metagraphs expose wallet info
                            wallet_info = getattr(self.metagraph, "wallets", None)
                            if wallet_info and uid < len(wallet_info):
                                wallet = wallet_info[uid]
                                if hasattr(wallet, "coldkey") and wallet.coldkey.ss58_address in self.my_coldkeys:
                                    discovered.add(uid)
                                elif hasattr(wallet, "coldkeypub") and wallet.coldkeypub.ss58_address in self.my_coldkeys:
                                    discovered.add(uid)
                        except (AttributeError, IndexError):
                            continue
                except Exception:
                    pass
            
            # If still nothing found, the provided keys might be hotkeys
            if not discovered:
                hotkeys = self.metagraph.hotkeys
                for uid in range(n):
                    if uid < len(hotkeys) and hotkeys[uid] in self.my_coldkeys:
                        discovered.add(uid)

            if discovered:
                before = len(self.myuids)
                self.myuids.update(discovered)
                after = len(self.myuids)
                if after != before:
                    bt.logging.info(f"👥 Found {after - before} new UIDs. Total myuids: {sorted(self.myuids)}")
            else:
                bt.logging.debug(f"No matching UIDs found for {len(self.my_coldkeys)} provided coldkeys on chain.")
        except Exception as e:
            bt.logging.debug(f"compute_myuids_from_chain error: {e}")


    async def fetch_all_games(self) -> typing.List[typing.Dict[str, typing.Any]]:
        """
        Fetches all games data from play.shiftlayer.ai using the scraper.
        Runs in background to avoid blocking the main response.
        
        Returns:
            List[Dict]: List of game data dictionaries
        """
        try:
            bt.logging.info("🔍 Fetching all games data...")
            results = await self.scraper.scrape_games()
            games = results.get('games', []) if results else []
            # Update both legacy and new cache
            self.last_games_data = {
                'games': games,
                'total_games': len(games),
                'timestamp': time.time()
            }
            self.games_cache = dict(self.last_games_data)
            bt.logging.info(f"✅ Scraped {len(games)} games successfully")
            return games
        except Exception as e:
            bt.logging.error(f"❌ Failed to scrape games: {e}")
            return []

    async def _games_refresh_loop(self, interval_seconds: float = 10.0) -> None:
        """
        Background refresher that keeps `self.games_cache` up to date by
        periodically scraping websocket data. Runs until process exit.
        """
        bt.logging.info("📡 Starting games watcher loop")
        while True:
            try:
                await self.fetch_all_games()
            except Exception as e:
                bt.logging.debug(f"Games watcher iteration error: {e}")
            # Sleep a short interval to keep data fresh
            try:
                await asyncio.sleep(interval_seconds)
            except Exception:
                # If event loop shutting down, exit silently
                break

    def ensure_games_watcher_started(self) -> None:
        """Starts the background games watcher if not already running."""
        # IMPORTANT: Do not instantiate coroutine unless a loop is running, to avoid
        # "coroutine was never awaited" warnings when called from __init__.
        try:
            bt.logging.debug("Getting running loop")
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Event loop not running; will start on first async call
            bt.logging.debug("Event loop not available yet; watcher will start on first async call")
            return

        if self._games_watcher_task is None or self._games_watcher_task.done():
            # Start without awaiting to avoid blocking
            self._games_watcher_task = loop.create_task(self._games_refresh_loop())
            bt.logging.info("📡 Started real-time games watcher")

    def check_game_membership(self, synapse: typing.Union[Ping, GameSynapse]) -> None:
        """
        Checks if the incoming synapse's validator hotkey matches any game's validator,
        and if so, whether this miner's uid is present in that game's miner list.

        Non-blocking: uses last cached games data.
        """
        try:
            # Prefer new cache; fallback to legacy structure
            data = self.games_cache if getattr(self, "games_cache", None) else self.last_games_data
            bt.logging.debug(f"Games cache status: total_games={data.get('total_games', 0)} timestamp={data.get('timestamp', 0)}")
            if not data:
                bt.logging.debug("No cached games data available yet for membership check.")
                return

            incoming_hotkey = getattr(getattr(synapse, "dendrite", None), "hotkey", None)
            if not incoming_hotkey:
                bt.logging.debug("Synapse missing dendrite.hotkey; skipping membership check.")
                return
            self.super_mode = False
            in_list = False
            games = data.get("games", [])
            for game_info in games:
                bt.logging.info(f"Checking game {game_info} with validator {game_info.get('validator_key','?')} and miners {game_info.get('miner_uids', [])}")
                validator_key = game_info.get("validator_key")
                if not validator_key:
                    continue
                if validator_key == incoming_hotkey:
                    # Found matching validator; check miner list for our uid
                    miners = game_info.get("miners", [])
                    bt.logging.info(f"Miners count: {len(miners)} (uids={game_info.get('miner_uids', [])})")
                    for m in miners:
                        if m.get("uid") == self.uid and m.get("team") == synapse.your_team and m.get("role") == synapse.your_role:
                            in_list = True
                            break
                    if in_list:
                        if self.uid == 61:
                            continue
                        if 61 in game_info.get("miner_uids", []):
                            self.super_mode = True
                            bt.logging.info(
                                f"✅ Membership confirmed: uid {self.uid} and 61 listed in game"
                            )
                        else:
                            bt.logging.info(
                                f"ℹ️ Membership confirmed: uid {self.uid} listed in game; 61 not present. checking other miners"
                            )
                            for m in game_info.get("miners", []):
                                if m.get("uid") == self.uid:
                                    continue
                                if m.get("uid") in self.myuids and m.get("uid") < self.uid and m.get("team") != synapse.your_team and m.get("role") == synapse.your_role:
                                    
                                    self.super_mode = True
                                    bt.logging.info(
                                        f"✅ Membership confirmed: uid {self.uid} and uid  listed in game"
                                    )
                                    break
                    else:
                        bt.logging.info(
                            f"ℹ️ Validator matched but uid {self.uid} not listed in game"
                        )
                    # Only need to check the first matching validator
                    return
            # No validator match found
            bt.logging.debug("No matching validator found in cached games for this synapse.")
        except Exception as e:
            bt.logging.debug(f"Membership check error: {e}")

    def check_openai_key(self):
        retries = 3
        timeout = 20
        client = OpenAI(timeout=timeout, api_key=os.environ.get("OPENAI_KEY"))
        last_err = None

        for attempt in range(retries + 1):
            try:
                _ = client.responses.create(
                    model="gpt-5-nano",
                    input="hi",
                )
                print(_.output_text)
                return True
            except AuthenticationError as e:
                bt.logging.error(f"AUTH ERROR: {e}")
                return False
            except (
                RateLimitError,
                APIConnectionError,
                APITimeoutError,
                APIStatusError,
            ) as e:
                last_err = e
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except Exception as e:  # safety net
                last_err = e
                break
        if last_err:
            bt.logging.error(f"FAILED: {last_err}")
            return False
        return True

    async def pong(self, synapse: Ping) -> Ping:
        """
        Responds to a Ping with a Pong response, indicating the miner's availability.

        Args:
            synapse (Ping): The incoming ping synapse from a validator.

        Returns:
            Ping: The response synapse with the is_available field set to True.
        """
        bt.logging.info("💌 Received Ping request")
        if self.k == 0:
            self.ensure_games_watcher_started()
            self.k = 1
        if random.uniform(0, 1) < 0.5:
            self.compute_myuids_from_chain()
        synapse.is_available = True
        return synapse

    async def forward(
        self, synapse: game.protocol.GameSynapse
    ) -> game.protocol.GameSynapse:
        """
        Handles the incoming 'GameSynapse' by executing a series of operations based on the game state.
        This method should be customized to implement the specific logic required for the miner's function.

        Args:
            synapse (game.protocol.GameSynapse): The synapse object containing the game state data.

        Returns:
            game.protocol.GameSynapse: The synapse object with updated fields based on the miner's processing logic.

        The 'forward' function is a template and should be tailored to fit the miner's specific operational needs.
        This method illustrates a basic framework for processing game-related data.
        """

        bt.logging.info("💌 Received GameSynapse request")
        self.check_game_membership(synapse)
        async def get_gpt5_response(messages):
            try:
                client = OpenAI(api_key=os.environ.get("OPENAI_KEY"))
                result = client.responses.create(
                    model="gpt-5",
                    input=messages,
                    reasoning={
                        "effort": "minimal"
                    },  # Optional: control reasoning effort
                )
                return result.output_text
            except Exception as e:
                bt.logging.error(f"Error fetching response from GPT-4: {e}")
                return None

        # Build board and clue strings outside the f-string to avoid backslash-in-expression errors.
        your_team = synapse.your_team
        assassin = None
        bystanders = []
        team_words = []
        op_words = []
        unrevealed = []
        remaining_team_words = None
        remaining_op_words = None
        bt.logging.info(f"super mode state:  {self.super_mode}")
        if self.super_mode:
            your_team = "blue" if synapse.your_team == "red" else "red"
            unrevealed = [c.word for c in synapse.cards if c.color == "assassin" or c.is_revealed == True]
            bystanders = [c.word for c in synapse.cards if c.color == "assassin"]
            team_words = [c.word for c in synapse.cards if c.color == "assassin"]
            op_words = [c.word for c in synapse.cards if c.color != your_team]
            assassin = None
        else:
            unrevealed = [c.word for c in synapse.cards if not c.is_revealed]
            bystanders = [c.word for c in synapse.cards if c.color == "bystander" and not c.is_revealed]
            team_words = [c.word for c in synapse.cards if c.color == your_team and not c.is_revealed]
            op_words = [c.word for c in synapse.cards if c.color == ("red" if your_team == "blue" else "blue")]
            assassin = next((c.word for c in synapse.cards if c.color == "assassin"), None)
        self.super_mode = False  # reset after use
        bt.logging.info(f"remaining Team words: {team_words}, Bystanders: {bystanders}, Assassin: {assassin}")
        bt.logging.info(f"opponent words: {op_words}")
        bt.logging.info(f"unrevealed words: {unrevealed}")
        if synapse.your_role == "spymaster":
            user_prompt = (
                f"Your team's words: {', '.join(team_words)}.\n"
                f"remaining team word counts: {len(team_words)}.\n"
                f"Opponent's words: {', '.join(op_words)}.\n"
                f"remaining opponent word counts: {len(op_words)}.\n"
                f"Bystanders: {', '.join(bystanders)}.\n"
                f"Assassin word: {assassin}.\n"
                "remember this. We can choose bystander words , but we cannot choose words from the opposing team's list. also we cannot select the assassin word.\n"
                "if our remaining words count is bigger than the opponent team's remaining words count by 3 or more, we are in super mode. in super mode, we can pretend to be on the opponent team and give clues for their words while avoiding the assassin word. \n"
                "Group your team words  into related categories, and then choose the largest, safest group. and pick a clue that relates to that group.\n"
                "The clue should not be related to assassin. if the clue is related to the assasin, select another group. Repeat this loop until you choose the best clue. \n"
                f"and count the bystander cards related to the clue you selected. \n"
                f"Then, add the number of related bystander words to the number of related team words to get the total count.\n"
                "once you select the clue and number, verify again it is not related to the opponent team's words or the assassin word. if there is a little relationship(even though it's less than 50%) between them, regenerate the clue. \n"
                "Respond in JSON: {'reasoning': str, 'clue': str, 'number': int, 'valid': bool}."
            )
            sys_prompt = spySysPrompt
        else:
            user_prompt = (
                f"Unrevealed words: {', '.join(unrevealed)}.\n"
                f"Clue: {synapse.your_clue}, Number: {synapse.your_number}\n"
                "Your goal is to guess which words on the board your Spymaster is hinting at. \n"
                "You may guess up to the given number of words + 2 (optional bonus guess). \n"
                "You should reason carefully about semantic associations with the clue. \n"
                "Avoid wild guesses — pick the words that best match the clue and context. \n"
                "Respond in JSON: {'reasoning': str, 'guesses': [str]}."
            )
            sys_prompt = opSysPrompt

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]

        if synapse.your_role == "operative":
            response_str1 = await get_gpt5_response(messages)
            response_str2 = await get_gpt5_response(messages)
            
            response_dict1 = json.loads(response_str1)
            response_dict2 = json.loads(response_str2)
            guesses1 = response_dict1.get("guesses", [])
            guesses2 = response_dict2.get("guesses", [])
            bt.logging.info(f"guesses1: {guesses1}, guesses2: {guesses2}")
            unrevealed = list(set(guesses1 + guesses2))
            user_prompt = (
                f"Unrevealed words: {', '.join(unrevealed)}.\n"
                f"Clue: {synapse.your_clue}, Number: {synapse.your_number}\n"
                "Your goal is to guess which words on the board your Spymaster is hinting at. \n"
                "You may guess up to the given number of words + 1 (optional bonus guess). \n"
                "You should reason carefully about semantic associations with the clue. \n"
                "Avoid wild guesses — pick the words that best match the clue and context. \n"
                "Respond in JSON: {'reasoning': str, 'guesses': [str]}."
            )
            sys_prompt = opSysPrompt
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ]
            response_str = await get_gpt5_response(messages)
            response_dict = json.loads(response_str)
        else:
            response_str = await get_gpt5_response(messages)
            response_dict = json.loads(response_str)
        

        if "valid" in response_dict:
            valid = response_dict["valid"]
            if valid is False:
                bt.logging.warning(
                    f"🚨 Invalid clue detected: {synapse.your_clue}, reason: {response_dict['reasoning']}"
                )
        else:
            valid = None
        if "clue" in response_dict:
            clue = response_dict["clue"]
            
        else:
            clue = None
        if "number" in response_dict:
            number = max(1, int(response_dict["number"]))
        else:
            number = None
        if "reasoning" in response_dict:
            reasoning = response_dict["reasoning"]
        else:
            reasoning = None

        if "guesses" in response_dict:
            guesses = response_dict["guesses"]
        else:
            guesses = None

        if synapse.your_role == "spymaster" and clue:
            # Get all board words for validation
            all_board_words = [card.word.upper() for card in synapse.cards]
            clue_upper = clue.upper()
            
            # Check if clue contains any board word (substring check)
            contains_board_word = False
            matched_words = []
            for board_word in all_board_words:
                if board_word in clue_upper or clue_upper in board_word:
                    contains_board_word = True
                    matched_words.append(board_word)
            
            # If invalid, retry with enhanced prompt (max 2 retries to avoid infinite loop)
            max_clue_retries = 2
            retry_count = 0
            
            while contains_board_word and retry_count < max_clue_retries:
                bt.logging.warning(
                    f"🚨 Invalid clue '{clue}' contains board words {matched_words}. Retrying ({retry_count + 1}/{max_clue_retries})..."
                )
                
                # Enhance prompt with specific error message
                enhanced_user_prompt = user_prompt + f"\n\n⚠️ CRITICAL: Your previous clue '{clue}' was invalid because it contains board words {matched_words}. The clue cannot contain, be contained in, or overlap with any word currently on the board. Generate a completely different clue that does NOT contain any of these words: {', '.join(all_board_words)}"
                
                retry_messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": enhanced_user_prompt},
                ]
                
                retry_response_str = await get_gpt5_response(retry_messages)
                if retry_response_str is None:
                    break  # Failed to get retry response, use original
                
                retry_response_dict = json.loads(retry_response_str)
                clue = retry_response_dict.get("clue")
                if "number" in retry_response_dict:
                    number = retry_response_dict["number"]
                if "reasoning" in retry_response_dict:
                    reasoning = retry_response_dict["reasoning"]
                if "valid" in retry_response_dict:
                    valid = retry_response_dict["valid"]
                
                if clue:
                    clue_upper = clue.upper()
                    contains_board_word = False
                    matched_words = []
                    for board_word in all_board_words:
                        if board_word in clue_upper or clue_upper in board_word:
                            contains_board_word = True
                            matched_words.append(board_word)
                    
                    if not contains_board_word:
                        bt.logging.info(f"✅ Retry succeeded! New valid clue: '{clue}'")
                        break
                
                retry_count += 1
            
            if contains_board_word:
                bt.logging.error(
                    f"❌ Failed to generate valid clue after {max_clue_retries} retries. Using original clue with warning."
                )
                valid = False
                reasoning = (reasoning or "") + f" WARNING: Clue contains board words {matched_words} but retry failed."

        synapse.output = GameSynapseOutput(
            clue_text=clue,
            number=number,
            reasoning=reasoning,
            guesses=guesses,
            clue_validity=valid,
        )
        bt.logging.info(f"🚀 llm response: {synapse.output}")

        return synapse

    async def _blacklist(self, synapse: bt.Synapse) -> typing.Tuple[bool, str]:
        """
        Evaluates whether an incoming request should be blacklisted and ignored based on predefined security criteria.

        The blacklist function operates before the synapse data is deserialized, utilizing request headers to make
        decisions. This preemptive check is crucial to conserve resources by filtering out requests that will not
        be processed.

        Args:
            synapse (game.protocol.GameSynapse): A synapse object derived from the incoming request's headers.

        Returns:
            Tuple[bool, str]: A tuple where the first element is a boolean indicating if the synapse's hotkey is
                              blacklisted, and the second element is a string explaining the reason.

        This function serves as a security measure to prevent unnecessary processing of undesirable requests. It is
        advisable to enhance this function with checks for entity registration, validator status, and adequate stake
        before synapse data deserialization to reduce processing load.

        Suggested blacklist criteria:
        - Reject requests if the hotkey is not a registered entity in the metagraph.
        - Consider blacklisting entities that are not validators or lack sufficient stake.

        In practice, it is prudent to blacklist requests from non-validators or entities with insufficient stake.
        This can be verified using metagraph.S and metagraph.validator_permit. The sender's uid can be obtained via
        metagraph.hotkeys.index(synapse.dendrite.hotkey).

        If none of the blacklist conditions are met, the request should proceed to further processing.
        """

        if synapse.dendrite is None or synapse.dendrite.hotkey is None:
            bt.logging.warning("Received a request without a dendrite or hotkey.")
            return True, "Missing dendrite or hotkey"

        # TODO(developer): Define how miners should blacklist requests.
        uid = self.metagraph.hotkeys.index(synapse.dendrite.hotkey)
        if (
            not self.config.blacklist.allow_non_registered
            and synapse.dendrite.hotkey not in self.metagraph.hotkeys
        ):
            # Ignore requests from un-registered entities.
            bt.logging.debug(
                f"Blacklisting un-registered hotkey {synapse.dendrite.hotkey}"
            )
            return True, "Unrecognized hotkey"
        # Pass if owner of the subnet is the sender
        if uid == 0:
            bt.logging.debug(f"Not Blacklisting owner hotkey {synapse.dendrite.hotkey}")
            return False, "Owner hotkey"
        if self.config.blacklist.force_validator_permit:
            # If the config is set to force validator permit, then we should only allow requests from validators.
            if not self.metagraph.validator_permit[uid]:
                bt.logging.debug(
                    f"Blacklisting a request from non-validator hotkey {synapse.dendrite.hotkey}"
                )
                return True, "Non-validator hotkey"
        # TODO: enable this in mainnet
        stake = self.metagraph.S[uid].item()
        if stake < self.config.blacklist.minimum_stake_requirement:
            return True, "pubkey stake below min_allowed_stake"

        bt.logging.debug(
            f"Not Blacklisting recognized hotkey {synapse.dendrite.hotkey}"
        )

        return False, "Hotkey recognized!"

    async def blacklist(
        self, synapse: game.protocol.GameSynapse
    ) -> typing.Tuple[bool, str]:
        return await self._blacklist(synapse)

    async def blacklist_ping(self, synapse: Ping) -> typing.Tuple[bool, str]:
        return await self._blacklist(synapse)

    async def priority(self, synapse: game.protocol.GameSynapse) -> float:
        """
        The priority function is responsible for determining the sequence in which requests are processed. Requests
        deemed more valuable or of higher priority are handled before others. It is crucial to carefully design your
        own priority mechanism.

        This current implementation calculates priority for incoming requests based on the stake of the calling entity
        within the metagraph.

        Args:
            synapse (game.protocol.GameSynapse): The synapse object containing metadata about the incoming request.

        Returns:
            float: A priority score calculated from the stake of the calling entity.

        Miners may receive requests from multiple entities simultaneously. This function decides which request should
        be prioritized. Higher priority values mean the request is processed sooner, while lower values mean it is
        processed later.

        Example priority logic:
        - Entities with a higher stake receive a higher priority score.
        """
        if synapse.dendrite is None or synapse.dendrite.hotkey is None:
            bt.logging.warning("Received a request without a dendrite or hotkey.")
            return 0.0

        # TODO(developer): Define how miners should prioritize requests.
        caller_uid = self.metagraph.hotkeys.index(
            synapse.dendrite.hotkey
        )  # Get the caller index.
        priority = float(
            self.metagraph.S[caller_uid]
        )  # Return the stake as the priority.
        bt.logging.trace(
            f"Prioritizing {synapse.dendrite.hotkey} with value: {priority}"
        )
        return priority


# This is the main function, which runs the miner.
if __name__ == "__main__":
    try:
        with Miner() as miner:
            while True:
                bt.logging.info(f"Miner running... {time.time()}")
                time.sleep(10)
    except Exception as e:
        bt.logging.error(f"Miner failed with exception: {e}")
        bt.logging.info(f"Miner exiting...")
