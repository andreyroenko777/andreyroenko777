-- Выдуманная модель записи в школьный кружок.
CREATE TABLE public.members (id bigint PRIMARY KEY, name text NOT NULL);
CREATE TABLE public.sessions (
  course_id int, number int, PRIMARY KEY (course_id, number)
);
CREATE TABLE public.enrollments (
  member_id bigint REFERENCES public.members (id),
  course_id integer,
  session_no int,
  note varchar(80) NOT NULL,
  PRIMARY KEY (member_id, course_id, session_no),
  FOREIGN KEY (session_no, course_id) REFERENCES public.sessions (course_id, number)
);
