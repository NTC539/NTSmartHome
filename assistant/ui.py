from assistant.router import normalize

def run_cli(engine, buttons=None):
    print("Команды: пауза, продолжи, дальше, назад, громче, тише,")
    print("         включи плейлист <имя>, что играет, выход")
    while True:
        try:
            text = input("> ")
        except (EOFError, KeyboardInterrupt):
            break
        if normalize(text) in ("выход", "exit", "quit"):
            break
        print(engine.handle(text))

def run_gui(router, buttons=()):
    import tkinter as tk
    root = tk.Tk()
    root.title("Ассистент")
    answer = tk.StringVar(value="Готов к командам")
    entry = tk.Entry(root)
    entry.pack(fill="x", padx=8, pady=(8, 4))

    def send(text=None):
        t = text if text is not None else entry.get()
        answer.set(router.route(t))
        entry.delete(0, "end")

    entry.bind("<Return>", lambda e: send())
    tk.Button(root, text="Отправить", command=send).pack(padx=8, pady=4)
    bar = tk.Frame(root)
    bar.pack(padx=8, pady=4)
    for b in buttons:                      # кнопки шлют ТОТ ЖЕ текст, что и голос потом
        tk.Button(bar, text=b, command=lambda t=b: send(t)).pack(side="left", padx=2)
    tk.Label(root, textvariable=answer, wraplength=520,
             justify="left").pack(padx=8, pady=8, fill="x")
    root.mainloop()