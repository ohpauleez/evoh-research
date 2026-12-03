"""CLI for frontier task qualification and empirical calibration."""
import argparse
import frontier

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['controls','solve','judge','batch','verify','report'])
    p.add_argument('--task',choices=list(frontier.FILES));p.add_argument('--model');p.add_argument('--replicate',type=int)
    p.add_argument('--episode')
    a=p.parse_args()
    if a.action=='controls':frontier.controls(a.task)
    elif a.action=='solve':frontier.solve(a.task,a.model,a.replicate)
    elif a.action=='judge':
        from scoring import judge
        judge(a.episode,a.model)
    elif a.action=='batch':
        from batch import batch
        batch()
    elif a.action=='verify':
        import json
        from assessment import verify
        print(json.dumps(verify(),indent=2))
    elif a.action=='report':
        from assessment import report
        report()
    else:raise SystemExit('Not implemented; no workload dispatched')
