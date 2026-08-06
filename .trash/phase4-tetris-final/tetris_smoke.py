#!/usr/bin/env python3
"""Tetris game using Python tkinter — tetris_smoke."""

import tkinter as tk
import random

# ── Constants ──────────────────────────────────────────────
BOARD_W = 10
BOARD_H = 20
CELL = 30
DROP_MS = 500
MOVE_MS = 50

COLORS = {
    'I': '#00f0f0', 'O': '#f0f000', 'T': '#a000f0',
    'S': '#00f000', 'Z': '#f00000', 'J': '#0000f0', 'L': '#f0a000',
}

SHAPES = {
    'I': [[(0,0),(1,0),(2,0),(3,0)],[(2,0),(2,1),(2,2),(2,3)],
          [(0,1),(1,1),(2,1),(3,1)],[(1,0),(1,1),(1,2),(1,3)]],
    'O': [[(0,0),(1,0),(0,1),(1,1)] for _ in range(4)],
    'T': [[(0,0),(1,0),(2,0),(1,1)],[(1,0),(0,1),(1,1),(1,2)],
          [(1,0),(0,1),(1,1),(2,1)],[(1,0),(1,1),(2,1),(1,2)]],
    'S': [[(1,0),(2,0),(0,1),(1,1)],[(1,0),(1,1),(2,1),(2,2)],
          [(1,1),(2,1),(0,2),(1,2)],[(0,0),(0,1),(1,1),(1,2)]],
    'Z': [[(0,0),(1,0),(1,1),(2,1)],[(2,0),(1,1),(2,1),(1,2)],
          [(0,1),(1,1),(1,2),(2,2)],[(1,0),(0,1),(1,1),(0,2)]],
    'J': [[(0,0),(0,1),(1,1),(2,1)],[(1,0),(2,0),(1,1),(1,2)],
          [(0,1),(1,1),(2,1),(2,2)],[(1,0),(1,1),(0,2),(1,2)]],
    'L': [[(2,0),(0,1),(1,1),(2,1)],[(1,0),(1,1),(1,2),(2,2)],
          [(0,1),(1,1),(2,1),(0,2)],[(0,0),(1,0),(1,1),(1,2)]],
}


class Piece:
    __slots__ = ('kind', 'rotation', 'cells', 'x', 'y')

    def __init__(self, kind):
        self.kind = kind
        self.rotation = 0
        self.cells = SHAPES[kind][0]
        self.x = (BOARD_W - max(c[0] for c in self.cells) - 1) // 2
        self.y = 0

    def rotated(self):
        return SHAPES[self.kind][(self.rotation + 1) % 4]

    def positions(self):
        for cx, cy in self.cells:
            yield self.x + cx, self.y + cy


class Board:
    def __init__(self):
        self.grid = [[None] * BOARD_W for _ in range(BOARD_H)]

    def collides(self, piece, dx=0, dy=0, cells=None):
        if cells is None:
            cells = piece.cells
        for cx, cy in cells:
            col = piece.x + cx + dx
            row = piece.y + cy + dy
            if col < 0 or col >= BOARD_W or row >= BOARD_H:
                return True
            if row >= 0 and self.grid[row][col] is not None:
                return True
        return False

    def lock(self, piece):
        for col, row in piece.positions():
            if 0 <= row < BOARD_H:
                self.grid[row][col] = piece.kind
        cleared = []
        for r in range(BOARD_H):
            if all(self.grid[r][c] is not None for c in range(BOARD_W)):
                cleared.append(r)
        return cleared

    def remove_rows(self, rows):
        for r in sorted(rows, reverse=True):
            self.grid.pop(r)
        for _ in range(len(rows)):
            self.grid.insert(0, [None] * BOARD_W)


class TetrisApp:
    PREVIEW_CS = 20

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Tetris — tetris_smoke")
        self.root.resizable(False, False)

        self.canvas = tk.Canvas(
            self.root, width=BOARD_W * CELL, height=BOARD_H * CELL,
            bg='#111111', highlightthickness=0,
        )
        self.canvas.grid(row=0, column=0, padx=8, pady=8)

        side = tk.Frame(self.root, bg='#222222')
        side.grid(row=0, column=1, sticky='ns', padx=(0, 8), pady=8)

        tk.Label(side, text="NEXT", fg='white', bg='#222222',
                 font=('Consolas', 12, 'bold')).pack(pady=(12, 4))
        self.preview_canvas = tk.Canvas(
            side, width=5 * self.PREVIEW_CS, height=5 * self.PREVIEW_CS,
            bg='#111111', highlightthickness=1, highlightbackground='#444444',
        )
        self.preview_canvas.pack()

        tk.Label(side, text="SCORE", fg='white', bg='#222222',
                 font=('Consolas', 12, 'bold')).pack(pady=(16, 4))
        self.score_var = tk.StringVar(value='0')
        tk.Label(side, textvariable=self.score_var, fg='#00ff00', bg='#222222',
                 font=('Consolas', 18, 'bold')).pack()

        tk.Label(side, text="LINES", fg='white', bg='#222222',
                 font=('Consolas', 12, 'bold')).pack(pady=(16, 4))
        self.lines_var = tk.StringVar(value='0')
        tk.Label(side, textvariable=self.lines_var, fg='#ffaa00', bg='#222222',
                 font=('Consolas', 18, 'bold')).pack()

        tk.Label(side,
                 text="Left/Right  move\nUp  rotate\nDown  soft drop\nSpace  hard drop\nP  pause\nR  restart",
                 fg='#888888', bg='#222222', font=('Consolas', 9),
                 justify='left').pack(side='bottom', pady=16)

        self.board = Board()
        self.piece = None
        self.next_piece = None
        self.score = 0
        self.lines_cleared = 0
        self.drop_delay = DROP_MS
        self.game_active = False
        self.paused = False
        self.after_id = None
        self._bag = []

        self._bind_keys()
        self._new_game()

    # ── key bindings ───────────────────────────────────────
    def _bind_keys(self):
        self.root.bind('<Left>', lambda e: self._shift(-1))
        self.root.bind('<Right>', lambda e: self._shift(1))
        self.root.bind('<Down>', lambda e: self._soft_drop())
        self.root.bind('<Up>', lambda e: self._rotate())
        self.root.bind('<space>', lambda e: self._hard_drop())
        self.root.bind('<p>', lambda e: self._toggle_pause())
        self.root.bind('<P>', lambda e: self._toggle_pause())
        self.root.bind('<r>', lambda e: self._restart())
        self.root.bind('<R>', lambda e: self._restart())

    def _new_game(self):
        self.board = Board()
        self.score = 0
        self.lines_cleared = 0
        self.drop_delay = DROP_MS
        self.game_active = True
        self.paused = False
        self._update_score()
        bag = list(SHAPES.keys())
        random.shuffle(bag)
        self.piece = Piece(bag[0])
        self.next_piece = Piece(bag[1])
        self._bag = bag[2:]
        self._draw()
        self._schedule()

    def _next_bag_piece(self):
        if not self._bag:
            self._bag = list(SHAPES.keys())
            random.shuffle(self._bag)
        kind = self._bag.pop(0)
        return Piece(kind)

    def _restart(self):
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
            self.after_id = None
        self._new_game()

    def _schedule(self):
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
        if self.game_active and not self.paused:
            self.after_id = self.root.after(self.drop_delay, self._tick)

    def _tick(self):
        if not self.game_active or self.paused:
            return
        if self.board.collides(self.piece, dy=1):
            self._lock_and_advance()
        else:
            self.piece.y += 1
            self._draw()
            self._schedule()

    def _shift(self, dx):
        if not self.game_active or self.paused or self.piece is None:
            return
        if not self.board.collides(self.piece, dx=dx):
            self.piece.x += dx
            self._draw()

    def _soft_drop(self):
        if not self.game_active or self.paused or self.piece is None:
            return
        if not self.board.collides(self.piece, dy=1):
            self.piece.y += 1
            self.score += 1
            self._update_score()
            self._draw()
            self._schedule()

    def _hard_drop(self):
        if not self.game_active or self.paused or self.piece is None:
            return
        distance = 0
        while not self.board.collides(self.piece, dy=1):
            self.piece.y += 1
            distance += 1
        self.score += distance * 2
        self._update_score()
        self._lock_and_advance()

    def _rotate(self):
        if not self.game_active or self.paused or self.piece is None:
            return
        new_cells = self.piece.rotated()
        if not self.board.collides(self.piece, cells=new_cells):
            self.piece.rotation = (self.piece.rotation + 1) % 4
            self.piece.cells = new_cells
            self._draw()
            return
        for dx in (-1, 1, -2, 2):
            if not self.board.collides(self.piece, dx=dx, cells=new_cells):
                self.piece.rotation = (self.piece.rotation + 1) % 4
                self.piece.cells = new_cells
                self.piece.x += dx
                self._draw()
                return

    def _lock_and_advance(self):
        cleared = self.board.lock(self.piece)
        if cleared:
            self.board.remove_rows(cleared)
            n = len(cleared)
            self.lines_cleared += n
            self.score += [0, 100, 300, 500, 800][n]
            self.drop_delay = max(50, DROP_MS - (self.lines_cleared // 5) * 30)
            self._update_score()
        self.piece = self.next_piece
        self.next_piece = self._next_bag_piece()
        if self.board.collides(self.piece):
            self.game_active = False
            self._draw()
            self._draw_game_over()
            return
        self._draw()
        self._schedule()

    def _toggle_pause(self):
        if not self.game_active:
            return
        self.paused = not self.paused
        if not self.paused:
            self._schedule()
        self._draw()

    def _update_score(self):
        self.score_var.set(str(self.score))
        self.lines_var.set(str(self.lines_cleared))

    # ── drawing ────────────────────────────────────────────
    def _draw(self):
        self.canvas.delete('all')
        for r in range(BOARD_H):
            for c in range(BOARD_W):
                color = self.board.grid[r][c]
                if color is not None:
                    self._draw_cell(self.canvas, c, r, COLORS[color], CELL)
        if self.piece and self.game_active and not self.paused:
            ghost_y = self.piece.y
            while not self.board.collides(self.piece, dy=(ghost_y - self.piece.y + 1)):
                ghost_y += 1
            for cx, cy in self.piece.cells:
                gx, gy = self.piece.x + cx, ghost_y + cy
                if 0 <= gy < BOARD_H:
                    x1, y1 = gx * CELL, gy * CELL
                    self.canvas.create_rectangle(
                        x1, y1, x1 + CELL, y1 + CELL,
                        outline=COLORS[self.piece.kind], width=2, dash=(3, 3))
        if self.piece and self.game_active and not self.paused:
            for cx, cy in self.piece.cells:
                col, row = self.piece.x + cx, self.piece.y + cy
                if row >= 0:
                    self._draw_cell(self.canvas, col, row, COLORS[self.piece.kind], CELL)
        if self.paused:
            self.canvas.create_rectangle(
                0, 0, BOARD_W * CELL, BOARD_H * CELL,
                fill='#000000', stipple='gray50')
            self.canvas.create_text(
                BOARD_W * CELL // 2, BOARD_H * CELL // 2,
                text='PAUSED', fill='white', font=('Consolas', 28, 'bold'))
        self._draw_preview()

    def _draw_cell(self, canvas, col, row, color, size):
        x1, y1 = col * size, row * size
        x2, y2 = x1 + size, y1 + size
        canvas.create_rectangle(x1, y1, x2, y2, fill=color, outline='#333333', width=1)
        canvas.create_line(x1 + 2, y1 + 2, x2 - 3, y1 + 2, fill='#ffffff', width=1)
        canvas.create_line(x1 + 2, y1 + 2, x1 + 2, y2 - 3, fill='#ffffff', width=1)
        canvas.create_line(x1 + 2, y2 - 3, x2 - 3, y2 - 3, fill='#000000', width=1)
        canvas.create_line(x2 - 3, y1 + 2, x2 - 3, y2 - 3, fill='#000000', width=1)

    def _draw_preview(self):
        self.preview_canvas.delete('all')
        if self.next_piece is None:
            return
        cells = self.next_piece.cells
        min_cx = min(c[0] for c in cells)
        max_cx = max(c[0] for c in cells)
        min_cy = min(c[1] for c in cells)
        max_cy = max(c[1] for c in cells)
        pw = max_cx - min_cx + 1
        ph = max_cy - min_cy + 1
        offset_x = (5 - pw) * self.PREVIEW_CS // 2
        offset_y = (5 - ph) * self.PREVIEW_CS // 2
        for cx, cy in cells:
            x = offset_x + (cx - min_cx) * self.PREVIEW_CS
            y = offset_y + (cy - min_cy) * self.PREVIEW_CS
            self.preview_canvas.create_rectangle(
                x, y, x + self.PREVIEW_CS, y + self.PREVIEW_CS,
                fill=COLORS[self.next_piece.kind], outline='#333333', width=1)

    def _draw_game_over(self):
        self.canvas.create_rectangle(
            0, 0, BOARD_W * CELL, BOARD_H * CELL,
            fill='#000000', stipple='gray25')
        self.canvas.create_text(
            BOARD_W * CELL // 2, BOARD_H * CELL // 2 - 20,
            text='GAME OVER', fill='#ff3333',
            font=('Consolas', 28, 'bold'))
        self.canvas.create_text(
            BOARD_W * CELL // 2, BOARD_H * CELL // 2 + 20,
            text='Press R to restart', fill='white',
            font=('Consolas', 14))

    def run(self):
        self.root.mainloop()


def main():
    app = TetrisApp()
    app.run()


if __name__ == '__main__':
    main()
