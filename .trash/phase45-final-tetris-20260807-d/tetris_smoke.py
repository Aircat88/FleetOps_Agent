import tkinter as tk
import random
import time

BOARD_WIDTH = 10
BOARD_HEIGHT = 20
CELL_SIZE = 30
PREVIEW_SIZE = 25

SHAPES = {
    "I": [[1, 1, 1, 1]],
    "O": [[1, 1], [1, 1]],
    "T": [[0, 1, 0], [1, 1, 1]],
    "S": [[0, 1, 1], [1, 1, 0]],
    "Z": [[1, 1, 0], [0, 1, 1]],
    "J": [[1, 0, 0], [1, 1, 1]],
    "L": [[0, 0, 1], [1, 1, 1]],
}

COLORS = {
    "I": "#00f0f0",
    "O": "#f0f000",
    "T": "#a000f0",
    "S": "#00f000",
    "Z": "#f00000",
    "J": "#0000f0",
    "L": "#f0a000",
}

class Tetris:
    def __init__(self):
        self.window = tk.Tk()
        self.window.title("Tetris Smoke")
        self.window.resizable(False, False)
        self.board = [[None] * BOARD_WIDTH for _ in range(BOARD_HEIGHT)]
        self.score = 0
        self.level = 1
        self.lines_cleared = 0
        self.game_over = False
        self.paused = False
        self.current_shape = None
        self.current_color = None
        self.current_x = 0
        self.current_y = 0
        self.current_rotation = 0
        self.next_shape = None
        self.next_color = None
        self.create_ui()
        self.bind_keys()
        self.new_piece()
        self.update()
        self.window.mainloop()

    def create_ui(self):
        main_frame = tk.Frame(self.window, bg="#333333")
        main_frame.pack(padx=10, pady=10)
        self.canvas = tk.Canvas(
            main_frame,
            width=BOARD_WIDTH * CELL_SIZE,
            height=BOARD_HEIGHT * CELL_SIZE,
            bg="#111111",
            highlightthickness=0
        )
        self.canvas.grid(row=0, column=0, padx=(0, 10))
        side = tk.Frame(main_frame, bg="#333333")
        side.grid(row=0, column=1, sticky="n")
        tk.Label(side, text="NEXT", fg="white", bg="#333333",
                 font=("Arial", 12, "bold")).pack(pady=(0, 5))
        self.next_canvas = tk.Canvas(
            side,
            width=4 * PREVIEW_SIZE,
            height=4 * PREVIEW_SIZE,
            bg="#222222",
            highlightthickness=0
        )
        self.next_canvas.pack(pady=(0, 10))
        tk.Label(side, text="SCORE", fg="white", bg="#333333",
                 font=("Arial", 12, "bold")).pack()
        self.score_label = tk.Label(side, text="0", fg="white", bg="#333333",
                                     font=("Arial", 14))
        self.score_label.pack(pady=(0, 10))
        tk.Label(side, text="LEVEL", fg="white", bg="#333333",
                 font=("Arial", 12, "bold")).pack()
        self.level_label = tk.Label(side, text="1", fg="white", bg="#333333",
                                     font=("Arial", 14))
        self.level_label.pack(pady=(0, 10))
        tk.Label(side, text="LINES", fg="white", bg="#333333",
                 font=("Arial", 12, "bold")).pack()
        self.lines_label = tk.Label(side, text="0", fg="white", bg="#333333",
                                     font=("Arial", 14))
        self.lines_label.pack(pady=(0, 10))
        controls = tk.Label(side, fg="#888888", bg="#333333",
                            font=("Arial", 8),
                            text="Arrows: Move/Rotate/Drop  |  Space: Hard Drop\nP: Pause  |  R: Restart")
        controls.pack(pady=(10, 0))

    def bind_keys(self):
        self.window.bind("<Left>", lambda e: self.move(-1))
        self.window.bind("<Right>", lambda e: self.move(1))
        self.window.bind("<Up>", lambda e: self.rotate())
        self.window.bind("<Down>", lambda e: self.soft_drop())
        self.window.bind("<space>", lambda e: self.hard_drop())
        self.window.bind("p", lambda e: self.toggle_pause())
        self.window.bind("P", lambda e: self.toggle_pause())
        self.window.bind("r", lambda e: self.restart())
        self.window.bind("R", lambda e: self.restart())

    def new_piece(self):
        if self.next_shape is None:
            self.next_shape, self.next_color = self.random_piece()
        self.current_shape = self.next_shape
        self.current_color = self.next_color
        self.current_rotation = 0
        self.current_x = BOARD_WIDTH // 2 - len(self.current_shape[0]) // 2
        self.current_y = 0
        self.next_shape, self.next_color = self.random_piece()
        if not self.is_valid_position(self.current_shape, self.current_x, self.current_y):
            self.game_over = True
        self.draw_next()

    def random_piece(self):
        name = random.choice(list(SHAPES.keys()))
        return SHAPES[name], COLORS[name]

    def is_valid_position(self, shape, x, y):
        for row_idx, row in enumerate(shape):
            for col_idx, cell in enumerate(row):
                if cell:
                    bx = x + col_idx
                    by = y + row_idx
                    if bx < 0 or bx >= BOARD_WIDTH:
                        return False
                    if by >= BOARD_HEIGHT:
                        return False
                    if by >= 0 and self.board[by][bx] is not None:
                        return False
        return True

    def rotate_shape(self, shape):
        rows = len(shape)
        cols = len(shape[0])
        rotated = [[0] * rows for _ in range(cols)]
        for r in range(rows):
            for c in range(cols):
                rotated[c][rows - 1 - r] = shape[r][c]
        return rotated

    def rotate(self):
        if self.game_over or self.paused:
            return
        rotated = self.rotate_shape(self.current_shape)
        for offset in [0, -1, 1, -2, 2]:
            if self.is_valid_position(rotated, self.current_x + offset, self.current_y):
                self.current_shape = rotated
                self.current_x += offset
                self.current_rotation = (self.current_rotation + 1) % 4
                self.draw()
                return

    def move(self, dx):
        if self.game_over or self.paused:
            return
        if self.is_valid_position(self.current_shape, self.current_x + dx, self.current_y):
            self.current_x += dx
            self.draw()

    def soft_drop(self):
        if self.game_over or self.paused:
            return
        if self.is_valid_position(self.current_shape, self.current_x, self.current_y + 1):
            self.current_y += 1
            self.draw()

    def hard_drop(self):
        if self.game_over or self.paused:
            return
        while self.is_valid_position(self.current_shape, self.current_x, self.current_y + 1):
            self.current_y += 1
        self.lock_piece()

    def lock_piece(self):
        shape = self.current_shape
        for row_idx, row in enumerate(shape):
            for col_idx, cell in enumerate(row):
                if cell:
                    bx = self.current_x + col_idx
                    by = self.current_y + row_idx
                    if by >= 0:
                        self.board[by][bx] = self.current_color
        self.clear_lines()
        self.new_piece()
        self.draw()

    def clear_lines(self):
        lines_to_clear = []
        for y in range(BOARD_HEIGHT):
            if all(self.board[y][x] is not None for x in range(BOARD_WIDTH)):
                lines_to_clear.append(y)
        if lines_to_clear:
            for y in sorted(lines_to_clear, reverse=True):
                self.board.pop(y)
            for _ in lines_to_clear:
                self.board.insert(0, [None] * BOARD_WIDTH)
            count = len(lines_to_clear)
            self.lines_cleared += count
            points = {1: 100, 2: 300, 3: 500, 4: 800}
            self.score += points.get(count, 0) * self.level
            self.level = self.lines_cleared // 10 + 1
            self.score_label.config(text=str(self.score))
            self.level_label.config(text=str(self.level))
            self.lines_label.config(text=str(self.lines_cleared))

    def toggle_pause(self):
        if self.game_over:
            return
        self.paused = not self.paused
        if not self.paused:
            self.update()

    def restart(self):
        self.board = [[None] * BOARD_WIDTH for _ in range(BOARD_HEIGHT)]
        self.score = 0
        self.level = 1
        self.lines_cleared = 0
        self.game_over = False
        self.paused = False
        self.next_shape = None
        self.next_color = None
        self.score_label.config(text="0")
        self.level_label.config(text="1")
        self.lines_label.config(text="0")
        self.new_piece()
        self.draw()
        self.update()

    def update(self):
        if self.game_over:
            self.draw_game_over()
            return
        if self.paused:
            self.window.after(100, self.update)
            return
        if self.is_valid_position(self.current_shape, self.current_x, self.current_y + 1):
            self.current_y += 1
            self.draw()
        else:
            self.lock_piece()
        speed = max(50, 500 - (self.level - 1) * 45)
        self.window.after(speed, self.update)

    def draw(self):
        self.canvas.delete("all")
        for y in range(BOARD_HEIGHT):
            for x in range(BOARD_WIDTH):
                color = self.board[y][x]
                if color:
                    self.draw_cell(self.canvas, x, y, color, CELL_SIZE)
        shape = self.current_shape
        for row_idx, row in enumerate(shape):
            for col_idx, cell in enumerate(row):
                if cell:
                    bx = self.current_x + col_idx
                    by = self.current_y + row_idx
                    if by >= 0:
                        self.draw_cell(self.canvas, bx, by, self.current_color, CELL_SIZE)
        for x in range(BOARD_WIDTH + 1):
            self.canvas.create_line(x * CELL_SIZE, 0, x * CELL_SIZE, BOARD_HEIGHT * CELL_SIZE, fill="#333333")
        for y in range(BOARD_HEIGHT + 1):
            self.canvas.create_line(0, y * CELL_SIZE, BOARD_WIDTH * CELL_SIZE, y * CELL_SIZE, fill="#333333")

    def draw_cell(self, canvas, x, y, color, size):
        x1 = x * size + 1
        y1 = y * size + 1
        x2 = x1 + size - 2
        y2 = y1 + size - 2
        canvas.create_rectangle(x1, y1, x2, y2, fill=color, outline="")
        canvas.create_line(x1, y1, x2, y1, fill="#ffffff", width=1)
        canvas.create_line(x1, y1, x1, y2, fill="#ffffff", width=1)
        canvas.create_line(x2, y1, x2, y2, fill="#000000", width=1)
        canvas.create_line(x1, y2, x2, y2, fill="#000000", width=1)

    def draw_next(self):
        self.next_canvas.delete("all")
        shape = self.next_shape
        color = self.next_color
        if shape:
            ox = (4 - len(shape[0])) // 2
            oy = (4 - len(shape)) // 2
            for row_idx, row in enumerate(shape):
                for col_idx, cell in enumerate(row):
                    if cell:
                        self.draw_cell(self.next_canvas, ox + col_idx, oy + row_idx, color, PREVIEW_SIZE)

    def draw_game_over(self):
        self.canvas.create_rectangle(0, 0, BOARD_WIDTH * CELL_SIZE, BOARD_HEIGHT * CELL_SIZE,
                                      fill="#000000", stipple="gray50")
        self.canvas.create_text(
            BOARD_WIDTH * CELL_SIZE // 2, BOARD_HEIGHT * CELL_SIZE // 2,
            text="GAME OVER", fill="#ff0000", font=("Arial", 24, "bold"))
        self.canvas.create_text(
            BOARD_WIDTH * CELL_SIZE // 2, BOARD_HEIGHT * CELL_SIZE // 2 + 30,
            text="Press R to restart", fill="#ffffff", font=("Arial", 12))

if __name__ == "__main__":
    Tetris()
