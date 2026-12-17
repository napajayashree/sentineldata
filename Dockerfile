# One image for every function; template.yaml picks the handler. pandas, pyarrow and scikit-learn
# together exceed the 250 MB limit of zip packages.
FROM public.ecr.aws/lambda/python:3.13
COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r requirements.txt
COPY src/sentineldata ${LAMBDA_TASK_ROOT}/sentineldata
CMD ["sentineldata.handlers.ingest.handler"]
