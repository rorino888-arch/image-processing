#!/usr/bin/env python3
"""
Clean WebSocket-aware scraper for play.shiftlayer.ai
Extracts game data, room information, and other dynamic content
"""

import asyncio
import json
import time
import re
from typing import List, Dict, Any
from playwright.async_api import async_playwright, Page, Browser
from bs4 import BeautifulSoup

class ShiftLayerScraper:
    def __init__(self):
        self.results = {}
        
    async def scrape_games(self) -> Dict[str, Any]:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,  # Set to True for headless operation
                args=['--no-sandbox', '--disable-dev-shm-usage']
            )
            
            try:
                page = await browser.new_page()
                
                # Inject browser-side WebSocket capture script
                await page.add_init_script("""
                    window.websocketMessages = [];
                    
                    console.log('WebSocket capture script loaded');
                    
                    // Capture WebSocket messages
                    const originalWebSocket = window.WebSocket;
                    window.WebSocket = function(url, protocols) {
                        console.log('WebSocket created:', url);
                        const ws = new originalWebSocket(url, protocols);
                        
                        ws.addEventListener('open', function(event) {
                            console.log('WebSocket opened:', url);
                        });
                        
                        ws.addEventListener('message', function(event) {
                            window.websocketMessages.push({
                                url: url,
                                data: event.data,
                                timestamp: Date.now()
                            });
                            console.log('WebSocket message received, count:', window.websocketMessages.length);
                        });
                        
                        ws.addEventListener('error', function(event) {
                            console.log('WebSocket error:', event);
                        });
                        
                        return ws;
                    };
                """)
                
                await page.goto('https://play.shiftlayer.ai/room', wait_until='networkidle')
                
                # Wait for WebSocket messages
                await asyncio.sleep(8)  # Increased wait time
                
                # Get captured WebSocket messages from browser
                websocket_messages = await page.evaluate("() => window.websocketMessages || []")
                
                    
                # Parse the WebSocket data to extract game information
                games = self.parse_websocket_data(websocket_messages)
                
                return {
                    'games': games,
                    'total_games': len(games),
                    'websocket_messages': websocket_messages,
                    'timestamp': time.time()
                }
                
            finally:
                await browser.close()
    
    def parse_websocket_data(self, websocket_messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Parse WebSocket messages to extract game data with validator keys and miners"""
        games = []
        
        for i, message in enumerate(websocket_messages):
            message_data = message.get('data', '')
            
            # Look for Socket.IO messages with updateRoomList
            if 'updateRoomList' in message_data:
                try:
                    # Parse the Socket.IO message format: 42["updateRoomList",[...]]
                    json_start = message_data.find('[')
                    if json_start != -1:
                        # Find the matching closing bracket
                        bracket_count = 0
                        json_end = json_start
                        for i, char in enumerate(message_data[json_start:], json_start):
                            if char == '[':
                                bracket_count += 1
                            elif char == ']':
                                bracket_count -= 1
                                if bracket_count == 0:
                                    json_end = i + 1
                                    break
                        
                        json_str = message_data[json_start:json_end]
                        parsed_data = json.loads(json_str)
                        
                        # Extract room data (second element in the array)
                        if len(parsed_data) > 1 and isinstance(parsed_data[1], list):
                            rooms = parsed_data[1]
                            
                            for room in rooms:
                                if isinstance(room, dict):
                                    # Extract validator key
                                    validator_key = room.get('validatorKey', '')
                                    
                                    # Extract miner information with UID, team, and role
                                    participants = room.get('participants', [])
                                    miners = []
                                    miner_uids = []  # Keep for backward compatibility
                                    miner_names = []  # Keep for backward compatibility
                                    
                                    
                                    for participant in participants:
                                        hot_key = participant.get('hotkey', '')  # Note: it's 'hotkey' not 'hotKey'
                                        name = participant.get('name', '')
                                        team = participant.get('team', '')
                                        role = participant.get('role', '')
                                        
                                        
                                        if hot_key and name:
                                            # Extract miner number from name (e.g., "Miner 48" -> 48)
                                            miner_match = re.search(r'Miner (\d+)', name)
                                            if miner_match:
                                                miner_num = int(miner_match.group(1))
                                                
                                                # Create miner object with all info
                                                miner_info = {
                                                    'uid': miner_num,
                                                    'team': team,
                                                    'role': role
                                                }
                                                miners.append(miner_info)
                                                
                                                # Backward compatibility
                                                miner_uids.append(miner_num)
                                                miner_names.append(hot_key)
                                    
                                    # Add game if we have validator key (miners can be empty)
                                    if validator_key:
                                        game_data = {
                                            'validator_key': validator_key,
                                            'miners': miners,
                                            'miner_uids': miner_uids,
                                            'game_id': room.get('_id', ''),
                                            'total_miners': len(miners),
                                            'status': 'waiting_for_players' if len(miners) == 0 else 'active'
                                        }
                                        
                                        # Avoid duplicates by checking game_id
                                        if not any(g.get('game_id') == game_data['game_id'] for g in games):
                                            games.append(game_data)
                                    
                except (json.JSONDecodeError, IndexError, KeyError) as e:
                    continue
        
        return games

async def main():
    """Main execution function"""
    scraper = ShiftLayerScraper()
    results = await scraper.scrape_games()
    
    if results and results.get('games'):
        print(f"\n📊 Found {results['total_games']} games:")
        for i, game in enumerate(results['games'], 1):
            print(f"\n🎮 Game {i}:")
            print(f"   Game ID: {game.get('game_id', 'N/A')}")
            print(f"   Validator Key: {game.get('validator_key', 'N/A')}")
            print(f"   Total Miners: {game.get('total_miners', 0)}")
            # Display detailed miner information
            miners = game.get('miners', [])
            miner_uids = game.get('miner_uids', [])
            if miners:
                for j, miner in enumerate(miners, 1):
                    team_icon = '🔴' if miner['team'] == 'red' else '🔵'
                    role_icon = '👑' if miner['role'] == 'spymaster' else '🎯'
                    print(f"      {j}. {team_icon} {role_icon} Miner {miner.get('uid','?')}")
            else:
                print("   Miners: ⏳ Waiting for players to join")
            # Display words with all attributes
            words = game.get('words', [])
            for k, word_data in enumerate(words, 1):
                word = word_data.get('word', '')
                color = word_data.get('color', '-')
                is_revealed = word_data.get('isRevealed', False)
                was_recently_revealed = word_data.get('wasRecentlyRevealed', False)
                
                # Format color display
                color_display = color if color != '-' else 'hidden'
                revealed_icon = '✓' if is_revealed else '✗'
                recent_icon = '🆕' if was_recently_revealed else '  '
                print(f"      {k:2d}. {recent_icon} {word:15s} - Color: {color_display:10s} - Revealed: {revealed_icon}")
        
        # Show WebSocket messages summary
        if results.get('websocket_messages'):
            print(f"\n🔌 WebSocket Messages Captured: {len(results['websocket_messages'])}")
        # Save results to JSON
        with open('/root/scrape/socket_data.json', 'w') as f:
            json.dump(results, f, indent=2)
        print(f"\n💾 Results saved to socket_data.json")
    else:
        print("❌ No games found")
if __name__ == "__main__":
    asyncio.run(main())
