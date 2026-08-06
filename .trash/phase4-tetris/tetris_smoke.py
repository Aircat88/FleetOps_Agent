"""Tetris game using Python tkinter."""
import tkinter as tk
import random

BOARD_W = 10
BOARD_H = 20
CELL = 30

SHAPES = [
    [[1, 1, 1, 1]],
    [[1, 1], [1, 1]],
    [[0, 1, 0], [1, 1, 1]],
    [[1, 0, 0], [1, 1, 1]],
    [[0, 0, 1], [1, 1, 1]],
    [[0, 1, 1], [1, 1, 0]],
    [[1, 1, 0], [0, 1, 1]],
]

COLORS = ['#00ffff', '#ffff00', '#aa00ff', '#0000ff', '#ff8800', '#00ff00', '#ff0000']


class Tetris:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Tetris Smoke")
        w = BOARD_W * CELL + 200
        h = BOARD_H * CELL + 40
        self.canvas = tk.Canvas(self.root, width=w, height=h, bg='#111')
        self.canvas.pack()
        self.board = [[0] * BOARD_W for _ in range(BOARD_H)]
        self.score = 0
        self.game_over = False
        self.current_shape = None
        self.current_color = None
        self.current_x = 0
        self.current_y = 0
        self.root.bind('<Left>', lambda e: self.move(-1))
        self.root.bind('<Right>', lambda e: self.move(1))
        self.root.bind('<Down>', lambda e: self.soft_drop())
        self.root.bind('<Up>', lambda e: self.rotate())
        self.root.bind('<space>', lambda e: self.hard_drop())
        self.spawn_piece()
        self.tick()
    def spawn_piece(self):
        idx = random.randint(0, len(SHAPES) - 1)
        self.current_shape = SHAPES[idx]
        self.current_color = COLORS[idx]
        self.current_x = BOARD_W // 2 - len(self.current_shape[0]) // 2
        self.current_y = 0
        if self.collision():
            self.game_over = True

    def collision(self, dx=0, dy=0, shape=None):
        if shape is None:
            shape = self.current_shape
        for y, row in enumerate(shape):
            for x, cell in enumerate(row):
                if cell:
                    nx = self.current_x + x + dx
                    ny = self.current_y + y + dy
                    if nx < 0 or nx >= BOARD_W or ny >= BOARD_H:
                        return True
                    if ny >= 0 and self.board[ny][nx]:
                        return True
        return False
    def move(self, dx):
        if self.game_over:
            return
        if not self.collision(dx=dx):
            self.current_x += dx
            self.draw()

    def rotate(self):
        if self.game_over:
            return
        shape = self.current_shape
        rotated = [[shape[y][x] for y in range(len(shape) - 1, -1, -1)]
                   for x in range(len(shape[0]))]
        if not self.collision(shape=rotated):
            self.current_shape = rotated
            self.draw()

    def soft_drop(self):
        if self.game_over:
            return
        if not self.collision(dy=1):
            self.current_y += 1
            self.draw()
        else:
            self.lock()

    def hard_drop(self):
        if self.game_over:
            return
        while not self.collision(dy=1):
            self.current_y += 1
        self.lock()
    # lock and clear_lines follow
    def lock(self): 
        for y, row in enumerate(self.current_shape): 
            for x, cell in enumerate(row): 
                if cell: 
                    by = self.current_y + y 
                    bx = self.current_x + x 
                    if by >= 0: 
                        self.board[by][bx] = self.current_color 
        self.clear_lines() 
        self.spawn_piece() 
        self.draw() 


test line
pts = {1: 100, 2: 300}
