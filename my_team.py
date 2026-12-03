# my_team.py
# Pacman Capture the Flag agent for the EUTOPIA contest.
#
# PARAMS       numbers that drive the behaviour; tools/aprender.py tunes them offline.
# EnemyTracker shared belief over where the hidden opponents are.
# TeamBrain    picks each agent's role every turn and splits the invaders between them.
# SmartAgent   one agent type that can attack, raid and defend; the brain says which.
#
# Positions coming from EnemyTracker are INFERENCES. Only get_agent_position(i) is a fact.

import json
import os
from collections import deque

from contest.capture_agents import CaptureAgent
from contest.game import Directions, Actions



# --- PARAMS START ---
PARAMS = {
    'return_threshold': 6,     # food carried before the attacker heads home
    'raid_threshold': 5,       # food carried before the defender ends a raid
    'passive_turns': 10,       # quiet turns before the defender goes out to raid
    'scared_switch': 6,        # scared for longer than this: the defender attacks instead
    'danger_radius': 1,        # cells around a ghost we refuse to step on
    'ghost_alert': 3,          # ghost distance that makes us turn back
    'avoid_pockets': 1,        # avoid dead ends with a ghost nearby
    'pocket_min_carry': 1,     # ...only when carrying at least this much
    'pocket_safe': 1,          # only enter a dead end if we can take the food and get out
                               # before any ghost reaches its mouth; 2 = seen ghosts only,
                               # 3 = only ghosts seen roaming deep in their own half
    'roam_depth': 5,           # ...how deep counts as roaming, for mode 3
    'double_defense': 0,       # both agents defend against two invaders
    'double_defense_carry': 0,
    'double_defense_dist': 99,
    'help_carry': 20,          # the attacker comes back to defend against a loaded invader
    'scared_raid_max_carry': 99,
    'stuck_turns': 40,         # turns without progress before trying another entry
    'stuck_mode': 0,           # 1 = measure my distance around the danger zone instead
    'stuck_defend': 0,
    'raid_max_aggr': 1.0,      # the defender only raids passive opponents
    'cut_exit': 0,
    'endgame_defend': 0,       # when ahead, defend for this many final turns (0 = never;
                               # turtling costs attack and does not slow them down)
    'intercept': 1,            # cut the invader off on its escape route instead of chasing it
    'intercept_min_carry': 3,  # ...only once it carries this much
    'intercept_slack': 0,
    'intercept_pick': 0,
    'intercept_hidden': 1,     # also act on an invader we only estimate
    'chase_dist': 2,           # this close to a visible invader, chase directly
    'intercept_fallback': 1,   # no reachable route cell: go to its nearest gate
    'pocket_trap': 1,          # invader inside a dead end: its exit is the mouth
    'pocket_kill': 0,
    'capsule_guard': 0,
    'capsule_radius': 6,
    'capsule_contain': 0,
    'contain_dist': 3,
    'seal': 2,                 # close every exit at once; 2 also seals our capsules
    'seal_press': 0,
    'seal_patience': 0,
    'gates': 0,
    'gate_enemy_w': 2.0,
    'zone_split': 0,
    'patrol_mode': 0,
    'leash_mode': 1,           # the defender only raids if it gets back before they arrive
    'leash_margin': 4,         # ...steps of slack over their estimated arrival
    'leash_k': 4,
    'leash_aggr': 0.1,         # ...only against opponents that invade this often
}
# --- PARAMS END ---

try:
    _override = os.environ.get('PACMAN_PARAMS')
    if _override:
        PARAMS.update(json.loads(_override))
except Exception:
    pass



def create_team(first_index, second_index, is_red,
                first='attack', second='defend', num_training=0):
    tracker = EnemyTracker()
    brain = TeamBrain(tracker)
    return [SmartAgent(first_index, tracker, brain, first),
            SmartAgent(second_index, tracker, brain, second)]




SONAR_NOISE = 6
SIGHT_RANGE = 5


def manhattan(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


class EnemyTracker:
    """Belief over each opponent's position.

    Exact discrete Bayes filter: the maze has few free cells, so an exact
    update is cheaper than particle filtering.
    """

    def __init__(self):
        self.initialized = False
        self.beliefs = {}
        self.prev_state = None

    def initialize(self, agent, game_state):
        if self.initialized:
            return
        self.initialized = True
        walls = game_state.get_walls()
        self.width = walls.width
        self.cells = [(x, y) for x in range(walls.width) for y in range(walls.height) if not walls[x][y]]
        self.neighbors = {c: list(set(Actions.get_legal_neighbors(c, walls))) for c in self.cells}
        self.enemies = agent.get_opponents(game_state)
        self.enemies_red = not agent.red
        for e in self.enemies:
            self.reset_to_start(e, game_state)

    def reset_to_start(self, enemy, game_state):
        self.beliefs[enemy] = {game_state.get_initial_agent_position(enemy): 1.0}

    def on_enemy_side(self, pos):
        """True if pos is on the opponent's own half, where it is a ghost."""
        is_red_half = pos[0] < self.width // 2
        return is_red_half == self.enemies_red

    def elapse_time(self, enemy):
        """The opponent moved: spread its belief over the neighbouring cells."""
        new = {}
        for pos, p in self.beliefs[enemy].items():
            nbrs = self.neighbors[pos]
            share = p / len(nbrs)
            for n in nbrs:
                new[n] = new.get(n, 0.0) + share
        self.beliefs[enemy] = new

    def observe(self, agent, game_state):
        """Fold in everything we learn this turn."""
        my_pos = game_state.get_agent_position(agent.index)
        team_positions = [game_state.get_agent_position(i) for i in agent.get_team(game_state)]
        distances = game_state.get_agent_distances()
        prev = self.prev_state

        eaten_food = set()
        if prev is not None:
            before = agent.get_food_you_are_defending(prev).as_list()
            now = set(agent.get_food_you_are_defending(game_state).as_list())
            eaten_food = {f for f in before if f not in now}
            before_caps = agent.get_capsules_you_are_defending(prev)
            now_caps = set(agent.get_capsules_you_are_defending(game_state))
            eaten_food |= {c for c in before_caps if c not in now_caps}

        for e in self.enemies:
            st = game_state.get_agent_state(e)
            pos = st.get_position()

            if pos is not None:
                self.beliefs[e] = {pos: 1.0}
                continue

            if prev is not None:
                pst = prev.get_agent_state(e)
                died = (pst.num_carrying > 0 and st.num_carrying == 0
                        and st.num_returned == pst.num_returned)
                ppos = pst.get_position()
                if ppos is not None and any(manhattan(ppos, t) <= 3 for t in team_positions):
                    died = True
                if died:
                    self.reset_to_start(e, game_state)
                    continue

            if eaten_food and st.is_pacman:
                candidates = [f for f in eaten_food if self.beliefs[e].get(f, 0) > 0] or list(eaten_food)
                if len(candidates) == 1 or len(self.enemies) == 1:
                    self.beliefs[e] = {candidates[0]: 1.0}
                    eaten_food.discard(candidates[0])
                    continue

            new = {}
            noisy = distances[e] if distances is not None else None
            for p, prob in self.beliefs[e].items():
                if st.is_pacman == self.on_enemy_side(p):
                    continue
                if any(manhattan(p, t) <= SIGHT_RANGE for t in team_positions):
                    continue
                if noisy is not None and abs(manhattan(my_pos, p) - noisy) > SONAR_NOISE:
                    continue
                new[p] = prob
            if not new:
                for p in self.cells:
                    if st.is_pacman == self.on_enemy_side(p):
                        continue
                    if any(manhattan(p, t) <= SIGHT_RANGE for t in team_positions):
                        continue
                    if noisy is not None and abs(manhattan(my_pos, p) - noisy) > SONAR_NOISE:
                        continue
                    new[p] = 1.0
            if not new:
                new = {game_state.get_initial_agent_position(e): 1.0}
            total = sum(new.values())
            self.beliefs[e] = {p: v / total for p, v in new.items()}

        self.prev_state = game_state

    def most_likely(self, enemy):
        b = self.beliefs.get(enemy)
        if not b:
            return None
        return max(b.items(), key=lambda kv: kv[1])[0]



ROLE_ATTACK = 'attack'
ROLE_RAID = 'raid'
ROLE_RETURN = 'return'
ROLE_DEFEND = 'defend'


class TeamBrain:
    """Assigns a role to each agent every turn.

    Every input it decides on is an observed FACT (is_pacman, num_carrying,
    scared_timer, score, time left). Estimated positions are only used inside
    a role, to move.
    """

    def __init__(self, tracker):
        self.tracker = tracker
        self.last_invasion = None
        self.roles = {}
        self.invasion_history = deque(maxlen=200)
        self.roam = {}

    def update(self, agent, game_state):
        tl = game_state.data.timeleft
        if self.last_invasion is None:
            self.last_invasion = tl
        invaded = any(game_state.get_agent_state(e).is_pacman for e in agent.get_opponents(game_state))
        if invaded:
            self.last_invasion = tl
        self.invasion_history.append(invaded)
        for e in agent.get_opponents(game_state):
            st = game_state.get_agent_state(e)
            pos = st.get_position()
            if pos is not None and not st.is_pacman:
                pos = (int(pos[0]), int(pos[1]))
                d = agent.gate_dist.get(pos, 0)
                if d > self.roam.get(e, 0):
                    self.roam[e] = d

    def aggressiveness(self):
        """Fraction of recent turns in which the opponent had an invader."""
        if not self.invasion_history:
            return 0.0
        return sum(self.invasion_history) / len(self.invasion_history)

    def decide_role(self, agent, game_state):
        me = game_state.get_agent_state(agent.index)
        invaders = [e for e in agent.get_opponents(game_state) if game_state.get_agent_state(e).is_pacman]
        moves_left = game_state.data.timeleft // 4
        endgame_lead = agent.get_score(game_state) > 0 and moves_left < PARAMS['endgame_defend']

        if agent.preferred == ROLE_ATTACK:
            if endgame_lead:
                return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND
            if PARAMS['double_defense'] and len(invaders) >= 2:
                carried = sum(game_state.get_agent_state(e).num_carrying for e in invaders)
                my_pos = me.get_position()
                d_home = min(agent.dist(my_pos, h) for h in agent.home_cells)
                if carried >= PARAMS['double_defense_carry'] and d_home <= PARAMS['double_defense_dist']:
                    return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND
            tl = game_state.data.timeleft
            if PARAMS['stuck_defend'] > 0 and me.num_carrying == 0 and not me.is_pacman \
                    and (agent.last_progress - tl) // 4 >= PARAMS['stuck_turns']:
                agent.stuck_defend_until = tl - 4 * PARAMS['stuck_defend']
                agent.last_progress = agent.stuck_defend_until
            if agent.stuck_defend_until is not None and tl > agent.stuck_defend_until:
                return ROLE_DEFEND
            if any(game_state.get_agent_state(e).num_carrying >= PARAMS['help_carry'] for e in invaders):
                return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND
            return ROLE_ATTACK

        if endgame_lead:
            return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND
        if invaders:
            max_carry = max(game_state.get_agent_state(e).num_carrying for e in invaders)
            if me.scared_timer > PARAMS['scared_switch'] and max_carry < PARAMS['scared_raid_max_carry']:
                return ROLE_RAID
            return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND
        passive_moves = (self.last_invasion - game_state.data.timeleft) // 4
        if passive_moves >= PARAMS['passive_turns'] and self.aggressiveness() < PARAMS['raid_max_aggr']:
            return ROLE_RAID
        return ROLE_RETURN if me.num_carrying > 0 else ROLE_DEFEND



class SmartAgent(CaptureAgent):

    def __init__(self, index, tracker, brain, preferred, time_for_computing=.1):
        super().__init__(index, time_for_computing)
        self.tracker = tracker
        self.brain = brain
        self.preferred = preferred
        self.start = None
        self.last_progress = None
        self.prev_food_count = None
        self.commit_target = None
        self.commit_until = None
        self.stuck_defend_until = None
        self.contain_cap = None
        self.seal_best = None
        self.seal_stall = 0

    def register_initial_state(self, game_state):
        CaptureAgent.register_initial_state(self, game_state)
        self.start = game_state.get_agent_position(self.index)
        self.walls = game_state.get_walls()
        w = self.walls.width
        home_x = w // 2 - 1 if self.red else w // 2
        self.home_cells = [(home_x, y) for y in range(self.walls.height) if not self.walls[home_x][y]]
        self.tracker.initialize(self, game_state)
        self.pockets = self.compute_pockets()
        self.enemy_side = {c for c in self.tracker.cells if not self.is_home_side(c)}
        self.precompute_defense()

    def precompute_defense(self):
        """Defensive structures, built once during the 15 s start-up allowance."""
        cells = self.tracker.cells
        self.home_set = {c for c in cells if self.is_home_side(c)}
        cross = 1 if self.red else -1
        self.gates = [h for h in self.home_cells
                      if 0 <= h[0] + cross < self.walls.width and not self.walls[h[0] + cross][h[1]]]
        if not self.gates:
            self.gates = list(self.home_cells)
        self.gate_dist = {c: min(self.dist(c, g) for g in self.gates) for c in cells}
        self.pocket_mouth = {}
        seen = set()
        for c0 in self.pockets:
            if c0 in seen:
                continue
            comp, mouths, stack = set(), set(), [c0]
            while stack:
                c = stack.pop()
                if c in comp:
                    continue
                comp.add(c)
                for n in Actions.get_legal_neighbors(c, self.walls):
                    if n == c:
                        continue
                    if n in self.pockets:
                        stack.append(n)
                    else:
                        mouths.add(n)
            seen |= comp
            if len(mouths) == 1:
                m = next(iter(mouths))
                for c in comp:
                    self.pocket_mouth[c] = m
        self.wait_cells = [c for c in self.home_set if self.gate_dist[c] <= 5 and c not in self.pockets] \
            or list(self.gates)
        self.post = None
        self.post_cost = None

    def compute_pockets(self):
        """Dead-end cells, found by repeatedly pruning leaves (cells with a single
        neighbour). What survives are the maze cycles; what is pruned are the dead ends.
        """
        cells = self.tracker.cells
        nbrs = {c: [n for n in Actions.get_legal_neighbors(c, self.walls) if n != c] for c in cells}
        degree = {c: len(nbrs[c]) for c in cells}
        queue = deque(c for c in cells if degree[c] <= 1)
        pockets = set()
        while queue:
            c = queue.popleft()
            if c in pockets:
                continue
            pockets.add(c)
            for n in nbrs[c]:
                if n not in pockets:
                    degree[n] -= 1
                    if degree[n] == 1:
                        queue.append(n)
        return pockets


    def is_home_side(self, pos):
        return (pos[0] < self.walls.width // 2) == self.red

    def moves_left(self, game_state):
        return game_state.data.timeleft // 4

    def dist(self, a, b):
        return self.get_maze_distance(a, b)

    def teammate(self, game_state):
        return [i for i in self.get_team(game_state) if i != self.index][0]

    def visible_enemies(self, game_state):
        out = []
        for i in self.get_opponents(game_state):
            st = game_state.get_agent_state(i)
            if st.get_position() is not None:
                out.append((i, st))
        return out

    def bfs_first_action(self, game_state, targets, blocked=frozenset()):
        """First step of the shortest path to the nearest reachable goal, avoiding
        blocked cells. None if there is no path.
        """
        start = game_state.get_agent_position(self.index)
        targets = set(targets) - set(blocked)
        if not targets:
            return None
        if start in targets:
            return Directions.STOP
        frontier = deque()
        seen = {start}
        for a in game_state.get_legal_actions(self.index):
            if a == Directions.STOP:
                continue
            nxt = Actions.get_successor(start, a)
            nxt = (int(nxt[0]), int(nxt[1]))
            if nxt in blocked or nxt in seen:
                continue
            seen.add(nxt)
            frontier.append((nxt, a))
        while frontier:
            pos, first = frontier.popleft()
            if pos in targets:
                return first
            for n in Actions.get_legal_neighbors(pos, self.walls):
                if n not in seen and n not in blocked:
                    seen.add(n)
                    frontier.append((n, first))
        return None

    def flee_action(self, game_state, threats):
        """The action that maximises the distance to the nearest threat."""
        my_pos = game_state.get_agent_position(self.index)
        best, best_val = None, -1
        for a in game_state.get_legal_actions(self.index):
            nxt = Actions.get_successor(my_pos, a)
            nxt = (int(nxt[0]), int(nxt[1]))
            d = min(self.dist(nxt, t) for t in threats)
            if nxt in self.pockets and my_pos not in self.pockets:
                d -= 0.5
            if d > best_val:
                best, best_val = a, d
        return best

    def bfs_dist(self, start, blocked):
        """Distances from start without stepping on 'blocked' (start always counts)."""
        dist = {start: 0}
        frontier = deque([start])
        while frontier:
            c = frontier.popleft()
            for n in Actions.get_legal_neighbors(c, self.walls):
                if n not in dist and n not in blocked:
                    dist[n] = dist[c] + 1
                    frontier.append(n)
        return dist

    def danger_zone(self, positions, radius=1):
        """Cells within radius of any of the given positions."""
        zone = set()
        for p in positions:
            frontier, seen = [p], {p}
            for _ in range(radius):
                nxt = []
                for c in frontier:
                    for n in Actions.get_legal_neighbors(c, self.walls):
                        if n not in seen:
                            seen.add(n)
                            nxt.append(n)
                frontier = nxt
            zone |= seen
        return zone


    def step_toward(self, game_state, cell, blocked=None):
        """One step toward 'cell' on our own side (STOP if already there). None if no path."""
        my_pos = game_state.get_agent_position(self.index)
        if my_pos == cell:
            return Directions.STOP
        return self.bfs_first_action(game_state, [cell], self.enemy_side if blocked is None else blocked)

    def route_cell(self, my_pos, ipos, goal, slack, pick, min_goal_dist=0):
        """A cell on the invader's shortest route ipos -> goal that we reach no later than
        it does (my_d <= inv_d + slack). None if there is none.
        pick 0: closest to goal (seals the exit); pick 1: closest to the invader.
        min_goal_dist: skip cells nearer than that to goal.
        """
        total = self.dist(ipos, goal)
        best, best_key = None, None
        for c in self.home_set:
            di = self.dist(ipos, c)
            dg = self.dist(c, goal)
            if di + dg != total or dg < min_goal_dist:
                continue
            dm = self.dist(my_pos, c)
            if dm > di + slack:
                continue
            key = (self.dist(c, goal), dm) if pick == 0 else (di, dm)
            if best_key is None or key < best_key:
                best, best_key = c, key
        return best

    def invader_exit(self, ipos):
        """Where the invader will leave: the mouth of its dead end, else its nearest gate."""
        if PARAMS['pocket_trap'] and ipos in self.pocket_mouth:
            return self.pocket_mouth[ipos]
        return min(self.gates, key=lambda g: self.dist(ipos, g))

    def intercept_action(self, game_state, my_pos, ipos):
        goal = self.invader_exit(ipos)
        cell = self.route_cell(my_pos, ipos, goal, PARAMS['intercept_slack'], PARAMS['intercept_pick'])
        if cell is None:
            if PARAMS['intercept_fallback']:
                gate = min(self.gates, key=lambda g: self.dist(ipos, g))
                return self.step_toward(game_state, gate)
            return None
        return self.step_toward(game_state, cell)

    def capsule_guard_action(self, game_state, my_pos, invaders):
        """Put ourselves between an approaching invader and our capsule."""
        caps = self.get_capsules_you_are_defending(game_state)
        mode = PARAMS['capsule_guard']
        best = None
        for cap in caps:
            for inv in invaders:
                d = self.dist(inv[0], cap)
                hot = d <= PARAMS['capsule_radius'] or (mode == 2 and d < self.dist(my_pos, cap))
                if hot and (best is None or d < best[0]):
                    best = (d, cap, inv[0])
        if best is None:
            return None
        _, cap, ipos = best
        if mode != 2:
            cell = self.route_cell(my_pos, ipos, cap, PARAMS['intercept_slack'], 0)
            if cell is None:
                return None
            return self.step_toward(game_state, cell)
        cell = self.route_cell(my_pos, ipos, cap, PARAMS['intercept_slack'], 0, min_goal_dist=1)
        if cell is None:
            nbrs = [n for n in Actions.get_legal_neighbors(cap, self.walls) if n != cap and n in self.home_set]
            if not nbrs:
                return None
            d_cap = self.dist(ipos, cap)
            on_route = [n for n in nbrs if self.dist(ipos, n) + 1 == d_cap] or nbrs
            cell = min(on_route, key=lambda n: self.dist(my_pos, n))
        return self.step_toward(game_state, cell)

    def seal_action(self, game_state, my_pos, ipos, mate_pos, caps=(), visible=False):
        """Seal and squeeze: close every exit at once instead of just one.

        The margin of a candidate cell n is, over all our border gates g,
        min d(invader, g) - d(us, g), where 'us' is the better of n and our
        defending team-mate. A margin >= 0 means the invader cannot leave through
        any gate: arriving at a gate together is enough, because deaths are checked
        after every move and a non-scared ghost eats the pacman. Among the moves
        that seal we prefer margin >= 1 (it survives the invader's next step) and
        then the one that closes in. None if no move seals. ipos may be an ESTIMATE.
        caps: capsules to seal too. There a tie is not enough, because the pacman
        eats the capsule before the collision is checked, so we must arrive strictly
        first.
        """
        gates = list(self.gates) + list(caps)
        strict = [0] * len(self.gates) + [1] * len(caps)
        d_inv = [self.dist(ipos, g) - strict[k] for k, g in enumerate(gates)]
        d_mate = [self.dist(mate_pos, g) for g in gates] if mate_pos is not None else None
        best, best_key = None, None
        for a in game_state.get_legal_actions(self.index):
            n = Actions.get_successor(my_pos, a)
            n = (int(n[0]), int(n[1]))
            if n in self.enemy_side:
                continue
            m = None
            for k, g in enumerate(gates):
                ours = self.dist(n, g)
                if d_mate is not None and d_mate[k] < ours:
                    ours = d_mate[k]
                v = d_inv[k] - ours
                if m is None or v < m:
                    m = v
                if m < 0:
                    break
            if m is None or m < 0:
                continue
            if PARAMS['seal_press'] == 2 or (visible and PARAMS['seal_press'] == 1):
                key = (self.dist(n, ipos), -min(m, 1))
            else:
                key = (-min(m, 1), self.dist(n, ipos))
            if best_key is None or key < best_key:
                best, best_key = a, key
        return best

    def capsule_contain_action(self, game_state, my_pos, ipos, can_eat):
        """Keep the capsule inside our dominance region: it is only safe if we reach
        the invader's route to it first. If the invader wins that race we do not
        press it, we go around, because harassing it only pushes it onto the capsule.
        ipos may be an ESTIMATE. None if no capsule is in play.
        """
        caps = self.get_capsules_you_are_defending(game_state)
        if not caps:
            self.contain_cap = None
            return None
        radius = PARAMS['capsule_radius'] + (2 if self.contain_cap is not None else 0)
        cap = min(caps, key=lambda c: self.dist(ipos, c))
        d_inv = self.dist(ipos, cap)
        if d_inv > radius:
            self.contain_cap = None
            return None
        self.contain_cap = cap
        if can_eat:
            return None
        cell = self.route_cell(my_pos, ipos, cap, 0, 0, min_goal_dist=1)
        if cell is not None:
            return self.step_toward(game_state, cell)
        k = PARAMS['contain_dist']
        near = self.danger_zone([ipos], k - 1)
        if my_pos not in near:
            targets = [c for c in self.home_set if c not in near and self.dist(c, cap) < d_inv]
            act = self.bfs_first_action(game_state, targets, self.enemy_side | near)
            if act is not None:
                return act
            return Directions.STOP
        best, best_d = Directions.STOP, self.dist(my_pos, ipos)
        for a in game_state.get_legal_actions(self.index):
            nxt = Actions.get_successor(my_pos, a)
            nxt = (int(nxt[0]), int(nxt[1]))
            if nxt in self.enemy_side:
                continue
            d = self.dist(nxt, ipos)
            if d > best_d:
                best, best_d = a, d
        return best

    def rival_eta(self, game_state):
        """Steps the first still-ghost opponent would need to reach our border: a low
        (pessimistic) quantile of its belief. An INFERENCE, not a fact.
        """
        eta = 999
        for e in self.get_opponents(game_state):
            if game_state.get_agent_state(e).is_pacman:
                continue
            belief = self.tracker.beliefs.get(e)
            if not belief:
                continue
            items = sorted((self.gate_dist[p], pr) for p, pr in belief.items())
            acc = 0.0
            for d, pr in items:
                acc += pr
                if acc >= 0.15:
                    eta = min(eta, d)
                    break
        return eta

    def leash_filter(self, game_state, food, my_pos):
        """Food the defender may take on a raid without ending up far from home."""
        mode = PARAMS['leash_mode']
        if mode == 1:
            limit = self.rival_eta(game_state) + PARAMS['leash_margin']
            return [f for f in food if self.dist(my_pos, f) + self.gate_dist[f] <= limit]
        if mode == 2:
            return [f for f in food if self.gate_dist[f] <= PARAMS['leash_k']]
        return food

    def gate_post(self, game_state, my_pos, mate_pos):
        """Waiting cell minimising the weighted distance to the gates. A gate's weight is
        the food and capsules near it times the opponent's estimated closeness.
        """
        food = self.get_food_you_are_defending(game_state).as_list() + \
            list(self.get_capsules_you_are_defending(game_state))
        enemies = [e for e in self.get_opponents(game_state)
                   if not game_state.get_agent_state(e).is_pacman and self.tracker.beliefs.get(e)]
        weights = {}
        for g in self.gates:
            food_w = 1.0 + sum(1.0 / (1 + self.dist(g, f)) for f in food)
            if enemies:
                near = 0.0
                for e in enemies:
                    near += sum(pr * 2.718281828 ** (-self.dist(p, g) / 4.0)
                                for p, pr in self.tracker.beliefs[e].items())
                enemy_w = 0.1 + PARAMS['gate_enemy_w'] * near / len(enemies)
            else:
                enemy_w = 1.0
            w = food_w * enemy_w
            if PARAMS['zone_split'] and mate_pos is not None and self.dist(mate_pos, g) < self.dist(my_pos, g):
                w *= 0.25
            weights[g] = w
        best, best_cost = None, None
        for c in self.wait_cells:
            cost = sum(w * self.dist(c, g) for g, w in weights.items())
            if best_cost is None or cost < best_cost:
                best, best_cost = c, cost
        if self.post is not None and self.post_cost is not None:
            old = sum(w * self.dist(self.post, g) for g, w in weights.items())
            if old <= best_cost * 1.05 + 0.5:
                best, best_cost = self.post, old
        self.post, self.post_cost = best, best_cost
        return best


    def update_progress(self, game_state):
        st = game_state.get_agent_state(self.index)
        tl = game_state.data.timeleft
        progress = (st.num_carrying, st.num_returned)
        if self.last_progress is None or progress != self.prev_food_count and \
                (progress[0] > self.prev_food_count[0] or progress[1] > self.prev_food_count[1]):
            self.last_progress = tl
        self.prev_food_count = progress

    def choose_action(self, game_state):
        self.update_progress(game_state)
        self.tracker.observe(self, game_state)
        self.brain.update(self, game_state)
        role = self.brain.decide_role(self, game_state)
        self.brain.roles[self.index] = role

        if role == ROLE_DEFEND:
            action = self.defend(game_state)
        elif role == ROLE_RETURN:
            action = self.attack(game_state, threshold=0, force_home=True)
        elif role == ROLE_RAID:
            action = self.attack(game_state, threshold=PARAMS['raid_threshold'], leash=True)
        else:
            action = self.attack(game_state, threshold=PARAMS['return_threshold'])

        legal = game_state.get_legal_actions(self.index)
        if action not in legal:
            action = Directions.STOP if Directions.STOP in legal else legal[0]
        nxt_enemy = (self.index + 1) % game_state.get_num_agents()
        if nxt_enemy in self.tracker.beliefs:
            self.tracker.elapse_time(nxt_enemy)
        return action


    def pocket_threats(self, game_state, seen_ghosts):
        """Opposing ghosts that could eat us: the ones we see (already filtered by
        scared_timer) plus, for the hidden ones, the tracker's most likely cell
        (an INFERENCE) when they are not scared.
        """
        threats = list(seen_ghosts)
        for e in self.get_opponents(game_state):
            st = game_state.get_agent_state(e)
            if st.is_pacman or st.scared_timer > 2 or st.get_position() is not None:
                continue
            est = self.tracker.most_likely(e)
            if est is not None:
                threats.append(est)
        return threats

    def pocket_food_safe(self, my_pos, f, threats):
        """Food f inside a dead end is safe if d(me, f) + d(f, mouth) < d(ghost, mouth)
        for every threat. In a one-cell corridor you cannot slip past a ghost: if it
        reaches the mouth first, we die.
        """
        m = self.pocket_mouth.get(f)
        if m is None:
            return True
        t = self.dist(my_pos, f) + self.dist(f, m)
        return all(t < self.dist(g, m) for g in threats)

    def attack(self, game_state, threshold, force_home=False, leash=False):
        my_state = game_state.get_agent_state(self.index)
        my_pos = my_state.get_position()
        carrying = my_state.num_carrying
        food = self.get_food(game_state).as_list()
        capsules = self.get_capsules(game_state)
        dist_home = min(self.dist(my_pos, h) for h in self.home_cells)
        moves_left = self.moves_left(game_state)

        ghosts = [st.get_position() for _, st in self.visible_enemies(game_state)
                  if not st.is_pacman and st.scared_timer <= 2]
        near_ghosts = [g for g in ghosts if self.dist(my_pos, g) <= PARAMS['ghost_alert']]

        if not my_state.is_pacman and my_state.scared_timer == 0:
            for _, st in self.visible_enemies(game_state):
                if st.is_pacman and self.dist(my_pos, st.get_position()) <= 3:
                    act = self.bfs_first_action(game_state, [st.get_position()], self.enemy_side)
                    if act is not None:
                        return act

        danger = self.danger_zone(ghosts, PARAMS['danger_radius']) if ghosts else set()
        blocked = danger
        if near_ghosts and PARAMS['avoid_pockets'] and my_pos not in self.pockets \
                and carrying >= PARAMS['pocket_min_carry']:
            blocked = blocked | self.pockets

        leash_idle = False
        invaded_now = any(game_state.get_agent_state(e).is_pacman for e in self.get_opponents(game_state))
        if leash and PARAMS['leash_mode'] and not invaded_now and self.brain.aggressiveness() >= PARAMS['leash_aggr']:
            food_t = self.leash_filter(game_state, food, my_pos)
            leash_idle = not food_t
            if leash_idle and not my_state.is_pacman:
                return self.defend(game_state)
        else:
            food_t = food

        safe_ok = None
        food_unfiltered = None
        if PARAMS['pocket_safe']:
            if PARAMS['pocket_safe'] == 1:
                threats = self.pocket_threats(game_state, ghosts)
            elif PARAMS['pocket_safe'] == 3:
                threats = [st.get_position() for e, st in self.visible_enemies(game_state)
                           if not st.is_pacman and st.scared_timer <= 2
                           and self.brain.roam.get(e, 0) >= PARAMS['roam_depth']]
            else:
                threats = list(ghosts)
            if threats:
                safe_food = [f for f in food_t if self.pocket_food_safe(my_pos, f, threats)]
                safe_ok = lambda f: self.pocket_food_safe(my_pos, f, threats)
                if safe_food:
                    food_unfiltered = food_t
                    food_t = safe_food

        go_home = (
            force_home
            or leash_idle
            or len(food) <= 2
            or (carrying > 0 and moves_left <= dist_home + 6)
            or (threshold > 0 and carrying >= threshold)
            or (carrying > 0 and near_ghosts)
        )

        if go_home:
            if carrying == 0 and not my_state.is_pacman and force_home:
                return Directions.STOP
            if near_ghosts and capsules:
                cap = min(capsules, key=lambda c: self.dist(my_pos, c))
                if self.dist(my_pos, cap) < dist_home:
                    act = self.bfs_first_action(game_state, [cap], blocked)
                    if act is not None:
                        return act
            act = self.bfs_first_action(game_state, self.home_cells, blocked)
            if act is not None:
                return act
            if near_ghosts:
                return self.flee_action(game_state, near_ghosts)
            act = self.bfs_first_action(game_state, self.home_cells)
            if act is not None:
                return act

        stuck_moves = (self.last_progress - game_state.data.timeleft) // 4
        if carrying == 0 and stuck_moves >= PARAMS['stuck_turns']:
            tl = game_state.data.timeleft
            if self.commit_target not in food or self.commit_until is None or tl < self.commit_until:
                guards = list(ghosts)
                for e in self.get_opponents(game_state):
                    if not game_state.get_agent_state(e).is_pacman:
                        est = self.tracker.most_likely(e)
                        if est is not None:
                            guards.append(est)
                cand = food
                if safe_ok is not None:
                    cand = [f for f in food if safe_ok(f)] or food
                if guards and cand and PARAMS['stuck_mode'] == 1:
                    dmine = self.bfs_dist(my_pos, danger)
                    reach = [f for f in cand if f in dmine]
                    if reach:
                        self.commit_target = max(reach, key=lambda f: min(self.dist(f, g) for g in guards)
                                                 - dmine[f])
                        self.commit_until = tl - 4 * 40
                elif guards and cand:
                    self.commit_target = max(cand, key=lambda f: min(self.dist(f, g) for g in guards)
                                             - self.dist(my_pos, f))
                    self.commit_until = tl - 4 * 40
            if self.commit_target in food:
                act = self.bfs_first_action(game_state, [self.commit_target], danger)
                if act is not None:
                    return act

        targets = food_t
        mate = self.teammate(game_state)
        if self.brain.roles.get(mate) in (ROLE_ATTACK, ROLE_RAID):
            mate_pos = game_state.get_agent_position(mate)
            mine = [f for f in food_t if self.dist(my_pos, f) <= self.dist(mate_pos, f)]
            if mine:
                targets = mine
        if near_ghosts:
            targets = targets + capsules
        act = self.bfs_first_action(game_state, targets, blocked)
        if act is None and targets is not food_t:
            act = self.bfs_first_action(game_state, food_t + capsules, blocked)
        if act is None and blocked is not danger:
            act = self.bfs_first_action(game_state, food_t + capsules, danger)
        if act is None and food_unfiltered is not None:
            act = self.bfs_first_action(game_state, food_unfiltered + capsules, blocked) \
                or self.bfs_first_action(game_state, food_unfiltered + capsules, danger)
        if act is not None:
            return act
        if near_ghosts:
            return self.flee_action(game_state, near_ghosts)
        return self.bfs_first_action(game_state, self.home_cells) or Directions.STOP


    def defend(self, game_state):
        my_state = game_state.get_agent_state(self.index)
        my_pos = my_state.get_position()

        if my_state.is_pacman:
            act = self.bfs_first_action(game_state, self.home_cells)
            if act is not None:
                return act

        invaders = []
        for i in self.get_opponents(game_state):
            st = game_state.get_agent_state(i)
            if not st.is_pacman:
                continue
            pos = st.get_position()
            if pos is not None:
                invaders.append((pos, st.num_carrying, True))
            else:
                est = self.tracker.most_likely(i)
                if est is not None:
                    invaders.append((est, st.num_carrying, False))

        if not invaders:
            self.contain_cap = None
            self.seal_best, self.seal_stall = None, 0
        if invaders:
            mate = self.teammate(game_state)
            mate_pos = game_state.get_agent_position(mate)
            mate_defends = self.brain.roles.get(mate) == ROLE_DEFEND and mate_pos is not None
            key = lambda pos, inv: (not inv[2], self.dist(pos, inv[0]) - 2 * inv[1])

            if mate_defends and len(invaders) >= 2:
                a, b = invaders[0], invaders[1]
                cost_ab = self.dist(my_pos, a[0]) + self.dist(mate_pos, b[0])
                cost_ba = self.dist(my_pos, b[0]) + self.dist(mate_pos, a[0])
                target = a if cost_ab <= cost_ba else b
            else:
                target = min(invaders, key=lambda inv: key(my_pos, inv))
            tpos = target[0]

            mate_closer = mate_defends and len(invaders) == 1 \
                and self.dist(mate_pos, tpos) < self.dist(my_pos, tpos)

            if PARAMS['capsule_contain'] and my_state.scared_timer == 0:
                can_eat = target[2] and self.dist(my_pos, tpos) <= 1
                act = self.capsule_contain_action(game_state, my_pos, tpos, can_eat)
                if act is not None:
                    return act

            give_up = PARAMS['seal_patience'] and self.seal_stall >= PARAMS['seal_patience']
            if PARAMS['seal'] and my_state.scared_timer == 0 and not give_up \
                    and not (target[2] and self.dist(my_pos, tpos) <= 1):
                mst = game_state.get_agent_state(mate)
                seal_mate = mate_pos if (mate_defends and len(invaders) == 1 and not mst.is_pacman
                                         and mst.scared_timer == 0) else None
                caps = self.get_capsules_you_are_defending(game_state) if PARAMS['seal'] == 2 else []
                act = self.seal_action(game_state, my_pos, tpos, seal_mate, caps, target[2])
                if act is None and caps and all(self.dist(tpos, c) > PARAMS['capsule_radius'] for c in caps):
                    act = self.seal_action(game_state, my_pos, tpos, seal_mate, (), target[2])
                if act is not None:
                    d_now = self.dist(my_pos, tpos)
                    if self.seal_best is None or d_now < self.seal_best:
                        self.seal_best, self.seal_stall = d_now, 0
                    else:
                        self.seal_stall += 1
                    return act

            if PARAMS['pocket_kill'] and my_state.scared_timer == 0 and target[2] and not mate_closer \
                    and tpos in self.pockets:
                mouth = self.pocket_mouth.get(tpos)
                if mouth is not None and self.dist(my_pos, mouth) <= self.dist(tpos, mouth):
                    act = self.bfs_first_action(game_state, [tpos], self.enemy_side)
                    if act is not None:
                        return act

            if my_state.scared_timer == 0 and (PARAMS['capsule_guard'] or PARAMS['intercept']):
                i_cut = mate_closer or not (mate_defends and len(invaders) == 1)
                close = target[2] and self.dist(my_pos, tpos) <= PARAMS['chase_dist']
                if PARAMS['capsule_guard'] == 2 and i_cut and close and self.dist(my_pos, tpos) > 1:
                    act = self.capsule_guard_action(game_state, my_pos, invaders)
                    if act is not None:
                        return act
                if i_cut and not close:
                    if PARAMS['capsule_guard']:
                        act = self.capsule_guard_action(game_state, my_pos, invaders)
                        if act is not None:
                            return act
                    if PARAMS['intercept'] and target[1] >= PARAMS['intercept_min_carry'] \
                            and (target[2] or PARAMS['intercept_hidden']):
                        act = self.intercept_action(game_state, my_pos, tpos)
                        if act is not None:
                            return act

            if mate_defends and len(invaders) == 1 and self.dist(mate_pos, tpos) < self.dist(my_pos, tpos) \
                    and self.dist(my_pos, tpos) > 3:
                our_food = self.get_food_you_are_defending(game_state).as_list()
                ahead = [f for f in our_food if self.dist(my_pos, f) < self.dist(tpos, f)]
                if ahead:
                    spot = min(ahead, key=lambda f: self.dist(tpos, f))
                else:
                    spot = min(self.home_cells, key=lambda h: self.dist(h, tpos))
                if my_pos == spot:
                    return Directions.STOP
                act = self.bfs_first_action(game_state, [spot], self.enemy_side)
                if act is not None:
                    return act

            if PARAMS['cut_exit'] and target[2] and target[1] > 0 and self.dist(my_pos, tpos) > 2:
                exits = [h for h in self.home_cells if self.dist(my_pos, h) < self.dist(tpos, h)]
                if exits:
                    escape = min(exits, key=lambda h: self.dist(h, tpos))
                    if my_pos != escape:
                        act = self.bfs_first_action(game_state, [escape], self.enemy_side)
                        if act is not None:
                            return act

            if my_state.scared_timer > 0 and target[2]:
                if self.dist(my_pos, tpos) <= 2:
                    return self.flee_action(game_state, [tpos])
                blocked = self.enemy_side | self.danger_zone([tpos], 1)
                return self.bfs_first_action(game_state, self.danger_zone([tpos], 2), blocked) or Directions.STOP
            act = self.bfs_first_action(game_state, [tpos], self.enemy_side)
            if act is not None:
                return act

        if PARAMS['gates']:
            mate = self.teammate(game_state)
            mate_pos = game_state.get_agent_position(mate) \
                if self.brain.roles.get(mate) == ROLE_DEFEND else None
            post = self.gate_post(game_state, my_pos, mate_pos)
            act = self.step_toward(game_state, post)
            if act is not None:
                return act

        guesses = [self.tracker.most_likely(i) for i in self.get_opponents(game_state)]
        guesses = [g for g in guesses if g is not None]
        if guesses and PARAMS['patrol_mode'] == 1:
            their_gates = list({min(self.gates, key=lambda gt: self.dist(g, gt)) for g in guesses})
            first = min(their_gates, key=lambda gt: min(self.dist(g, gt) for g in guesses))
            post = min(self.home_cells, key=lambda h: (max(self.dist(h, gt) for gt in their_gates),
                                                       self.dist(h, first)))
        elif guesses:
            nearest_enemy = min(guesses, key=lambda g: min(self.dist(g, h) for h in self.home_cells))
            post = min(self.home_cells, key=lambda h: self.dist(h, nearest_enemy))
        else:
            post = self.home_cells[len(self.home_cells) // 2]
        if my_pos == post:
            return Directions.STOP
        return self.bfs_first_action(game_state, [post], self.enemy_side) or Directions.STOP
