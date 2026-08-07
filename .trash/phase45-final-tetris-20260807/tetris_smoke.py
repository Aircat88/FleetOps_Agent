"""Tetris ? Python tkinter, standard library only."""
import tkinter as tk
import random

COLS, ROWS, CELL = 10, 20, 30
SHAPES = {
    "I": [[(0,0),(1,0),(2,0),(3,0)], [(0,0),(0,1),(0,2),(0,3)]],
    "O": [[(0,0),(1,0),(0,1),(1,1)]],
    "T": [[(0,0),(1,0),(2,0),(1,1)], [(0,0),(0,1),(0,2),(1,1)],
          [(1,0),(0,1),(1,1),(2,1)], [(0,0),(1,0),(0,1),(0,2)]],
    "S": [[(1,0),(2,0),(0,1),(1,1)], [(0,0),(0,1),(1,1),(1,2)]],
    "Z": [[(0,0),(1,0),(1,1),(2,1)], [(1,0),(0,1),(1,1),(0,2)]],
    "J": [[(0,0),(0,1),(1,1),(2,1)], [(0,0),(1,0),(0,1),(0,2)],
          [(0,0),(1,0),(2,0),(2,1)], [(1,0),(1,1),(0,2),(1,2)]],
    "L": [[(2,0),(0,1),(1,1),(2,1)], [(0,0),(0,1),(0,2),(1,2)],
          [(0,0),(1,0),(2,0),(0,1)], [(0,0),(1,0),(1,1),(1,2)]],
}
COLORS = {"I":"#00f0f0","O":"#f0f000","T":"#a000f0",
          "S":"#00f000","Z":"#f00000","J":"#0000f0","L":"#f0a000"}

class Tetris:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Tetris Smoke")
        self.root.resizable(False, False)
        self.canvas = tk.Canvas(self.root, width=COLS*CELL,
                                height=ROWS*CELL, bg="#111")
        self.canvas.pack(side=tk.LEFT, padx=(10,10), pady=10)
        side_w = 6*CELL
        self.side = tk.Canvas(self.root, width=side_w, height=ROWS*CELL,
                              bg="#222", highlightthickness=0)
        self.side.pack(side=tk.RIGHT, padx=(0,10), pady=10)
        self.board = [[None for _ in range(COLS)] for _ in range(ROWS)]
        self.score = 0
        self.lines_cleared = 0
        self.game_over_flag = False
        self.paused = False
        self.bag = []
        self._refill_bag()
        self.cur_shape, self.cur_rot = None, 0
        self.cur_x, self.cur_y = 0, 0
        self.next_shape = self._pull()
        self.root.bind("<Key>", self._on_key)
        self._spawn()
        self._draw_all()
        self._tick()
        self.root.mainloop()

    def _refill_bag(self):
        bag = list(SHAPES.keys())
        random.shuffle(bag)
        self.bag = bag

    def _pull(self):
        if not self.bag:
            self._refill_bag()
        return self.bag.pop()

    def _spawn(self):
        self.cur_shape = self.next_shape
        self.next_shape = self._pull()
        self.cur_rot = 0
        self.cur_x = COLS // 2 - 1
        self.cur_y = 0
        if self._collides():
            self.game_over_flag = True

    def _cells(self, shape=None, rot=None, ox=None, oy=None):
        if shape is None:
            shape, rot = self.cur_shape, self.cur_rot
            ox, oy = self.cur_x, self.cur_y
        return [(x+ox, y+oy) for (x,y) in SHAPES[shape][rot % len(SHAPES[shape])]]

    def _collides(self, shape=None, rot=None, ox=None, oy=None):
        for x, y in self._cells(shape, rot, ox, oy):
            if x < 0 or x >= COLS or y >= ROWS:
                return True
            if y >= 0 and self.board[y][x] is not None:
                return True
        return False

    def _draw_all(self):
        self.canvas.delete("all")
        for y in range(ROWS):
            for x in range(COLS):
                if self.board[y][x] is not None:
                    self._draw_cell(self.canvas, x, y, COLORS[self.board[y][x]])
        if not self.game_over_flag:
            for x, y in self._cells():
                if y >= 0:
                    self._draw_cell(self.canvas, x, y, COLORS[self.cur_shape])
        self.side.delete("all")
        self.side.create_text(3*CELL, 2*CELL, text=f"Score: {self.score}",
                              fill="#fff", font=("TkFixedFont", 14), anchor="center")
        self.side.create_text(3*CELL, 4*CELL, text=f"Lines: {self.lines_cleared}",
                              fill="#fff", font=("TkFixedFont", 14), anchor="center")
        self.side.create_text(3*CELL, 7*CELL, text="Next:",
                              fill="#aaa", font=("TkFixedFont", 12), anchor="center")
        preview = SHAPES[self.next_shape][0]
        for x, y in preview:
            px, py = x + 3*CELL - CELL, y + 8*CELL
            self._draw_cell(self.side, x, y, COLORS[self.next_shape],
                            canvas=self.side, offset_x=3*CELL-CELL, offset_y=8*CELL)
        if self.game_over_flag:
            self.canvas.create_text(COLS*CELL//2, ROWS*CELL//2,
                text="GAME OVER", fill="#f00", font=("TkFixedFont", 28, "bold"))

    def _draw_cell(self, canvas, x, y, color, canvas=None, offset_x=0, offset_y=0):
        c = canvas or self.canvas
        x1 = offset_x + x * CELL
        y1 = offset_y + y * CELL
        c.create_rectangle(x1, y1, x1+CELL, y1+CELL,
                           fill=color, outline="#333", width=2)

    def _lock(self):
        for x, y in self._cells():
            if y < 0:
                self.game_over_flag = True
                return
            self.board[y][x] = self.cur_shape
        lines = self._clear_lines()
        if lines:
            self.lines_cleared += lines
            self.score += [0, 100, 300, 500, 800][lines]
        self._spawn()

    def _clear_lines(self):
        keep = [row for row in self.board if any(c is None for c in row)]
        cleared = ROWS - len(keep)
        for _ in range(cleared):
            keep.insert(0, [None for _ in range(COLS)])
        self.board = keep
        return cleared

    def _move(self, dx, dy):
        if not self._collides(ox=self.cur_x+dx, oy=self.cur_y+dy):
            self.cur_x += dx
            self.cur_y += dy
            return True
        return False

    def _rotate(self):
        new_rot = (self.cur_rot + 1) % len(SHAPES[self.cur_shape])
        if not self._collides(rot=new_rot):
            self.cur_rot = new_rot

    def _hard_drop(self):
        while self._move(0, 1):
            pass
        self._lock()
        self._draw_all()

    def _on_key(self, event):
        if self.game_over_flag:
            return
        k = event.keysym
        if k == "p":
            self.paused = not self.paused
            if not self.paused:
                self._tick()
            return
        if self.paused:
            return
        if k == "Left":
            self._move(-1, 0)
        elif k == "Right":
            self._move(1, 0)
        elif k == "Down":
            if not self._move(0, 1):
                self._lock()
        elif k == "Up":
            self._rotate()
        elif k == "space":
            self._hard_drop()
            return
        self._draw_all()

    def _tick(self):
        if self.game_over_flag or self.paused:
            return
        if not self._move(0, 1):
            self._lock()
        self._draw_all()
        self.root.after(500, self._tick)

if __name__ == "__main__":
    Tetris()
