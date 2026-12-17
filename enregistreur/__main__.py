import multiprocessing
import sys


def entry() -> int:
    multiprocessing.freeze_support()  # indispensable pour l'exécutable Windows
    if len(sys.argv) >= 3 and sys.argv[1] == "--postcall":
        from enregistreur.postcall import main as post_main

        return post_main(sys.argv[2])
    if len(sys.argv) >= 2 and sys.argv[1] == "--download-models":
        from enregistreur.setup_models import main as dl_main

        return dl_main()
    from enregistreur.gui import main

    return main()


if __name__ == "__main__":
    sys.exit(entry())
